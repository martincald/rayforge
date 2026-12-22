import asyncio
import inspect
import logging
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from gettext import gettext as _
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
)

from ....context import RayforgeContext
from ....core.varset import HostnameVar, PortVar, VarSet
from ....core.varset.hostnamevar import is_valid_hostname_or_ip
from ....pipeline.encoder.base import EncodedOutput, OpsEncoder
from ...models.coordinate_system import CoordinateSystem
from ...models.default_profile import ILAB_614_PROFILE
from ...models.laser import LaserHead, LaserType
from ...transport import TransportStatus
from ...transport.udp import UdpTransport
from ..driver import (
    Axis,
    DeviceStatus,
    Driver,
    DriverMaturity,
    DriverPrecheckError,
    DriverSetupError,
    Pos,
    PWMParams,
)
from .ruida_client import USB_HANDSHAKE_TIMEOUT, RuidaClient
from .ruida_encoder import RuidaEncoder, build_rd_bytes
from .ruida_maps import CARD_ID_TO_MODEL
from .ruida_transport import RuidaTransport
from .ruida_usb_transport import (
    RuidaUsbTransport,
    UsbDeviceAbsentError,
    VcpDeviceInfo,
)

if TYPE_CHECKING:
    from raygeo.ops import Ops

    from ....core.doc import Doc
    from ...models.head import Head
    from ...models.laser import Laser
    from ...models.machine import Machine


logger = logging.getLogger(__name__)


def _job_size_mm(ops: "Ops") -> tuple[float, float]:
    """
    The width and height of the box a job anchors at the head.

    That is its cut geometry, which the encoder normalizes to the
    head. A job that cuts nothing -- Go Scale's travel-only outline --
    is measured by its travel instead, or it would have no size and
    its start corner would never move the head.
    """
    min_x, min_y, max_x, max_y = ops.rect()
    if min_x == max_x and min_y == max_y:
        min_x, min_y, max_x, max_y = ops.rect(include_travel=True)
    return max_x - min_x, max_y - min_y


class _UsbTrafficCounter:
    """
    Wraps a RuidaUsbTransport to tally bytes sent/received for the
    Diagnostics UI (RuidaDiagnostics.usb_bytes_sent/received).

    RuidaUsbTransport (ruida_usb_transport.py) is owned by a different
    package and exposes no byte counters of its own; rather than add
    that surface there, this thin duck-typed wrapper -- built entirely
    in this file -- forwards every call RuidaClient and RuidaDriver
    make on a transport (decoded_received, status_changed,
    is_connected, connect, disconnect, send_command, send,
    stream_command) and counts
    bytes on the way through. decoded_received/status_changed are the
    SAME Signal objects the wrapped transport uses, so connecting to
    them here behaves identically to connecting to the transport
    directly.
    """

    def __init__(self, transport: RuidaUsbTransport) -> None:
        self._transport = transport
        self.decoded_received = transport.decoded_received
        self.status_changed = transport.status_changed
        self.bytes_sent = 0
        self.bytes_received = 0
        self.decoded_received.connect(self._on_received)

    def _on_received(self, sender, data: bytes) -> None:
        self.bytes_received += len(data)

    @property
    def is_connected(self) -> bool:
        return self._transport.is_connected

    async def connect(self) -> None:
        await self._transport.connect()

    async def disconnect(self) -> None:
        await self._transport.disconnect()

    async def send_command(self, command: bytes) -> None:
        self.bytes_sent += len(command)
        await self._transport.send_command(command)

    async def send(self, data: bytes) -> None:
        self.bytes_sent += len(data)
        await self._transport.send(data)

    async def stream_command(
        self, command: bytes, should_stop: Callable[[], bool]
    ) -> bool:
        self.bytes_sent += len(command)
        return await self._transport.stream_command(command, should_stop)


@dataclass
class RuidaDiagnostics:
    """
    A snapshot of connection-level facts about a RuidaDriver, for the
    Device settings diagnostics UI. Answers exactly the questions the
    silent-timeout investigation needed: which ports, did the response
    port bind, and did anything ever come back.

    The usb_* fields are new for the USB transport (package U3) and
    default to values that describe "not on USB", so every pre-U3
    caller that builds this dataclass without naming them (the UDP
    diagnostics tests) keeps working unchanged.
    """

    driver_class: str
    host: str | None
    port: int | None
    jog_port: int | None
    response_port: int
    response_port_bound: bool | None
    response_port_error: str | None
    last_enq_sent_at: float | None
    last_ack_received_at: float | None
    connection: str = "udp"
    usb_backend: str | None = None
    usb_port: str | None = None
    usb_device: str | None = None
    usb_bytes_sent: int = 0
    usb_bytes_received: int = 0
    # The USB connection check: None until one ran, then whether
    # the card-ID read was answered.
    usb_handshake_ok: bool | None = None
    card_id: int | None = None
    model_name: str | None = None


class RuidaDriver(Driver):
    """
    Driver for Ruida laser controllers using UDP protocol.

    Implements the Driver interface with unit conversion (mm ↔ µm)
    and uses RuidaClient for communication with the controller.
    """

    label = _("Ruida (UDP)")
    subtitle = _("Connect to a Ruida laser controller over UDP")
    supports_settings = False
    reports_granular_progress = False
    uses_gcode = False
    maturity = DriverMaturity.STABLE
    native_overscan = True
    CONNECTION_TIMEOUT = 2.0
    HOMING_TIMEOUT = 40.0
    RECONNECT_INTERVAL = 5.0
    # A cable being plugged in is waited for more eagerly; the log
    # hears of a device that stays absent once a minute.
    USB_ABSENT_RETRY_INTERVAL = 1.0
    USB_ABSENT_LOG_INTERVAL = 60.0
    KEEPALIVE_INTERVAL = 1.0
    # Over USB the controller answers no bare ENQ: the connection
    # check is a card-ID read and the keepalive a status read.
    USB_HANDSHAKE_TIMEOUT = USB_HANDSHAKE_TIMEOUT
    USB_KEEPALIVE_INTERVAL = 2.0
    USB_KEEPALIVE_MISS_LIMIT = 3
    POSITION_POLL_INTERVAL = 0.5
    # The connection loop wakes on this tick and lets each activity
    # own its own deadline. Sleeping a whole keepalive interval made
    # POSITION_POLL_INTERVAL unreachable.
    LOOP_TICK_INTERVAL = 0.1
    RESPONSE_PORT = 40200
    # Homing and move-to are positioning, not cutting: they run at the
    # profile's max travel speed, falling back to 200 mm/s.
    DEFAULT_TRAVEL_SPEED = 12000  # mm/min
    # Press-and-hold jog runs at the speed the panel shows. This is
    # only the seed for the moment before the UI has pushed one, and
    # it matches the jog speed row's own default so the two agree.
    DEFAULT_JOG_SPEED = 12000  # mm/min, 200 mm/s
    # Jobs default to the anchor ref point (D8 12), matching RDWorks, so
    # cuts start at the origin the user set on the panel. The WCS itself
    # stays user-selectable; this only picks the initial slot.
    DEFAULT_WCS = "REF0"
    STATUS_POLL_INTERVAL = 0.5
    # How long a job waits for a poll already in flight to finish
    # before its first chunk. The longest is a position poll: three
    # reads of CONNECTION_TIMEOUT each.
    POLL_DRAIN_TIMEOUT = 7.0
    # Consecutive unanswered status reads before a completion wait
    # decides the controller is gone rather than busy.
    STATUS_MISS_LIMIT = 8
    FRAME_CORNER_TOLERANCE_UM = 1000
    FRAME_CORNER_TIMEOUT = 15.0
    FRAME_POLL_INTERVAL = 0.2
    # Go Scale waits at each corner until the head is this close, or
    # for this long, before it sends the next one.
    SCALE_CORNER_TOLERANCE_UM = 500
    SCALE_CORNER_TIMEOUT = 15.0
    MACHINE_STATUS_ADDRESS = 0x0400
    STATUS_JOB_RUNNING_BIT = 0x00000001
    # Press-and-hold jog: a chain of short moves, never one run to the
    # bed limit, so a release ends within one step whether or not D8 01
    # brakes a rapid (MOTION_AUDIT.md MOT-05). The head stops this far
    # inside the limit so a hold that runs to the end never drives into
    # the hard stop.
    JOG_LIMIT_MARGIN_MM = 1.0
    # One hold step is as far as the jog speed carries the head in this
    # time, kept within these lengths: long enough not to crawl at a
    # low speed, short enough that a release that is never braked
    # still stops close by at a high one.
    JOG_HOLD_STEP_TIME = 0.15  # s
    JOG_HOLD_STEP_MIN_UM = 500
    JOG_HOLD_STEP_MAX_UM = 5000
    # A single-step jog is "settled" once the head is this close to the
    # commanded target, or once the move's own travel time plus this
    # grace period has passed. A hold polls at the same interval.
    JOG_SETTLE_TOLERANCE_UM = 500
    JOG_SETTLE_GRACE = 1.0
    JOG_SETTLE_POLL_INTERVAL = 0.05

    def __init__(self, context: RayforgeContext, machine: "Machine"):
        super().__init__(context, machine)
        self.host = None
        self.port = None
        self.jog_port = None
        self.response_port = self.RESPONSE_PORT
        self._udp_transport = None
        self._ruida_transport = None
        self._jog_udp_transport = None
        self._client = None
        # USB connection (package U3): which backend was resolved,
        # the configured device pin, and the byte-counting wrapper
        # around the transport, for the Diagnostics UI.
        self._connection = "udp"
        self._usb_backend_resolved: str | None = None
        self._usb_serial: str | None = None
        self._usb_transport: RuidaUsbTransport | None = None
        self._usb_traffic: _UsbTrafficCounter | None = None
        self._usb_handshake_ok: bool | None = None
        self._card_id: int | None = None
        self._response_received = asyncio.Event()
        self._connection_task: asyncio.Task | None = None
        self._card_info_task: asyncio.Task | None = None
        self._keep_running = False
        self._is_connected = False
        self._response_timeout = self.CONNECTION_TIMEOUT
        self._polling_suspensions = 0
        # Clear while the connection loop's keepalive or polls are
        # awaiting the wire. Suspending polling stops the next one,
        # not the one already sent, so a job waits on this too.
        self._poller_idle = asyncio.Event()
        self._poller_idle.set()
        # The two axes are reported in separate replies, so they are
        # cached separately; _last_known_pos is only a position once
        # both halves are in.
        self._last_x_um: int | None = None
        self._last_y_um: int | None = None
        self._jog_keys_down: set[tuple[str, int]] = set()
        # The press-and-hold sequence, from the first key down until a
        # stop has waited it out (_hold_jog, _stop_jog_motion).
        self._hold_task: asyncio.Task | None = None
        # True while any interactive motion is in flight -- a jog, a
        # single step, or a start-corner move. It is the ignore
        # interlock: input that arrives while it is set is dropped,
        # never queued.
        self._jog_busy = False
        self._jog_speed_mm_min = self.DEFAULT_JOG_SPEED
        # A job owns the wire while it uploads and runs: interactive
        # motion is refused for the duration rather than interleaved
        # into the upload, or into the job the controller is running.
        self._job_running = False
        # The epoch of a job that is being encoded: it holds the interlock,
        # but nothing moves yet. A stop makes it an old one.
        self._encoding_epoch: int | None = None
        # Every halt bumps this. A start-corner move captures it on
        # entry and abandons itself the moment it changes, so a stop
        # that came from anywhere -- Stop button, key release, focus
        # loss, disconnect -- ends the move, and its job, too.
        self._frame_epoch = 0

    @property
    def _last_known_pos(self) -> tuple[int, int] | None:
        """Where the head is in machine space, or None if unknown."""
        if self._last_x_um is None or self._last_y_um is None:
            return None
        return (self._last_x_um, self._last_y_um)

    @_last_known_pos.setter
    def _last_known_pos(self, value: tuple[int, int] | None) -> None:
        if value is None:
            self._last_x_um = None
            self._last_y_um = None
        else:
            self._last_x_um, self._last_y_um = value

    @property
    def _suppress_polling(self) -> bool:
        """Whether background polling is currently suspended."""
        return self._polling_suspensions > 0

    @contextmanager
    def _polling_suspended(self):
        """
        Hold off background polling for the duration of a block.

        A counter rather than a flag: a job upload and an interactive
        move can overlap, and the inner one's exit must not hand the poller
        back to the outer one mid-send.
        """
        self._polling_suspensions += 1
        try:
            yield
        finally:
            self._polling_suspensions = max(0, self._polling_suspensions - 1)

    @contextmanager
    def _head_taken(self):
        """
        Hold the busy interlock while one motion, or one stop, lasts.

        A stop that comes in between bumps the frame epoch and holds the
        interlock from then on. Only what holds it last frees it: a motion
        that notices late that it was stopped must not free it under the
        next one.
        """
        epoch = self._frame_epoch
        self._jog_busy = True
        try:
            yield
        finally:
            if self._frame_epoch == epoch:
                self._jog_busy = False

    @property
    def machine_space_wcs(self) -> str:
        return "MACHINE"

    @property
    def machine_space_wcs_display_name(self) -> str:
        return _("Machine Coordinates")

    @property
    def supported_wcs(self) -> list[str]:
        if not self._client:
            return [self.machine_space_wcs]
        return list(self._client.ref_points)

    @property
    def resource_uri(self) -> str | None:
        if self.host:
            return f"udp://{self.host}:{self.port} (jog: {self.jog_port})"
        return None

    def get_diagnostics(self) -> RuidaDiagnostics:
        """A snapshot for the Device settings diagnostics UI."""
        response_port_bound = None
        response_port_error = None
        if self._udp_transport is not None:
            response_port_bound = self._udp_transport.is_connected
            response_port_error = self._udp_transport.last_bind_error

        last_enq_sent_at = None
        last_ack_received_at = None
        if self._client is not None:
            last_enq_sent_at = self._client.last_enq_sent_at
            last_ack_received_at = self._client.last_ack_received_at

        usb_port = None
        usb_device = None
        if self._connection == "usb":
            transport = self._usb_transport
            device = transport.device if transport else None
            if device is not None:
                usb_device = f"{device.description} ({device.serial})"
                if isinstance(device, VcpDeviceInfo):
                    usb_port = device.port
            else:
                # Nothing opened yet: report the configured selection,
                # the pin if one was set, else that one is found.
                usb_device = self._usb_serial or _("auto (first device found)")

        return RuidaDiagnostics(
            driver_class=type(self).__name__,
            host=self.host,
            port=self.port,
            jog_port=self.jog_port,
            response_port=self.response_port,
            response_port_bound=response_port_bound,
            response_port_error=response_port_error,
            last_enq_sent_at=last_enq_sent_at,
            last_ack_received_at=last_ack_received_at,
            connection=self._connection,
            usb_backend=self._usb_backend_resolved,
            usb_port=usb_port,
            usb_device=usb_device,
            usb_bytes_sent=(
                self._usb_traffic.bytes_sent if self._usb_traffic else 0
            ),
            usb_bytes_received=(
                self._usb_traffic.bytes_received if self._usb_traffic else 0
            ),
            usb_handshake_ok=self._usb_handshake_ok,
            card_id=self._card_id,
            model_name=CARD_ID_TO_MODEL.get(self._card_id),
        )

    @classmethod
    def expected_ports(cls) -> dict[str, int]:
        """
        The canonical ilab-614 ports: the values a fresh install
        seeds (``default_profile.ILAB_614_PROFILE``) plus this
        class's own response-port default. Read from those two
        sources of truth rather than repeated here -- they are
        exactly the numbers a drifted profile needs restored (see
        ``port_mismatches``).
        """
        default_args = ILAB_614_PROFILE["machine"]["driver_args"]
        return {
            "port": default_args["port"],
            "jog_port": default_args["jog_port"],
            "response_port": cls.RESPONSE_PORT,
        }

    @classmethod
    def port_mismatches(
        cls, driver_args: dict[str, Any]
    ) -> dict[str, tuple[Any, int]]:
        """
        Compares a saved profile's ports against ``expected_ports``.

        A key missing from ``driver_args`` is not a mismatch:
        ``_setup_implementation`` falls back to the same canonical
        default, so the effective port is already correct. Returns
        ``{field: (actual, expected)}`` for each port that differs.
        """
        mismatches: dict[str, tuple[Any, int]] = {}
        for key, expected in cls.expected_ports().items():
            actual = driver_args.get(key, expected)
            if actual != expected:
                mismatches[key] = (actual, expected)
        return mismatches

    @classmethod
    def precheck(cls, **kwargs: Any) -> None:
        if kwargs.get("connection", "udp") == "usb":
            # No UDP endpoint is in play over USB, so there is no
            # hostname to validate.
            return
        host = kwargs.get("host", "")
        if not is_valid_hostname_or_ip(host):
            raise DriverPrecheckError(
                _("Invalid hostname or IP address: '{host}'").format(host=host)
            )

    @classmethod
    def get_setup_vars(cls) -> "VarSet":
        # connection (udp | usb) and the usb_serial pin are chosen on
        # the Device settings page instead; usb_backend (auto | d2xx |
        # vcp) is a profile-only override.
        return VarSet(
            vars=[
                HostnameVar(
                    key="host",
                    label=_("Hostname"),
                    description=_(
                        "The IP address or hostname of the Ruida controller"
                    ),
                ),
                PortVar(
                    key="port",
                    label=_("Main Port"),
                    description=_(
                        "The UDP port for main commands (default: 50200)"
                    ),
                    default=50200,
                ),
                PortVar(
                    key="jog_port",
                    label=_("Jog Port"),
                    description=_(
                        "The UDP port for jog commands (default: 50207)"
                    ),
                    default=50207,
                ),
            ]
        )

    def supports_pwm(self, head: "Head") -> bool:
        return (
            isinstance(head, LaserHead) and head.laser_type != LaserType.DIODE
        )

    def get_pwm_params(self, head: "Head") -> PWMParams | None:
        if not isinstance(head, LaserHead) or not self.supports_pwm(head):
            return None
        return PWMParams(
            frequency=head.pwm_frequency,
            max_frequency=head.max_pwm_frequency,
            pulse_width=head.pulse_width,
            min_pulse_width=head.min_pulse_width,
            max_pulse_width=head.max_pulse_width,
        )

    @classmethod
    def create_encoder(cls, machine: "Machine") -> "OpsEncoder":
        return RuidaEncoder()

    def _setup_implementation(self, **kwargs: Any) -> None:
        self._connection = kwargs.get("connection", "udp")
        if self._connection == "usb":
            self._setup_usb(**kwargs)
        else:
            self._setup_udp(**kwargs)

    def _setup_udp(self, **kwargs: Any) -> None:
        host = kwargs.get("host", "")
        port = kwargs.get("port", 50200)
        jog_port = kwargs.get("jog_port", 50207)
        response_port = kwargs.get("response_port", self.RESPONSE_PORT)
        if not host:
            raise DriverSetupError(_("Hostname must be configured."))

        self.host = host
        self.port = port
        self.jog_port = jog_port
        self.response_port = response_port

        self._udp_transport = UdpTransport(
            host, port, local_port=response_port
        )
        self._ruida_transport = RuidaTransport(self._udp_transport)
        self._jog_udp_transport = UdpTransport(host, jog_port)
        self._jog_ruida_transport = RuidaTransport(self._jog_udp_transport)
        self._client = RuidaClient(
            self._ruida_transport,
            jog_transport=self._jog_ruida_transport,
        )

        self._client.state_changed.connect(self._on_state_changed)
        self._ruida_transport.status_changed.connect(self._on_status_changed)
        self._client.position_updated.connect(self._on_position_updated)

        self._init_coordinate_systems()

    def _setup_usb(self, **kwargs: Any) -> None:
        """
        Wire up a direct-USB connection via RuidaUsbTransport.

        There is no jog port over USB (it is a single stream), so the
        client is built with no jog_transport; RuidaClient already
        falls back to the main transport for every command in that
        case (only connect/disconnect special-case a jog transport).
        """
        usb_backend_setting = kwargs.get("usb_backend", "auto")
        usb_serial = kwargs.get("usb_serial") or None
        backend = self._resolve_usb_backend(usb_backend_setting)
        self._usb_backend_resolved = backend
        self._usb_serial = usb_serial

        # Both backends find the FTDI device on each connect, so a
        # missing pin is not a setup error.
        raw_transport = RuidaUsbTransport(
            backend=backend, usb_serial=usb_serial
        )
        self._usb_transport = raw_transport
        self._usb_traffic = _UsbTrafficCounter(raw_transport)
        self._ruida_transport = self._usb_traffic
        self._udp_transport = None
        self._jog_udp_transport = None
        self._jog_ruida_transport = None
        self._client = RuidaClient(self._ruida_transport)

        self._client.state_changed.connect(self._on_state_changed)
        self._ruida_transport.status_changed.connect(self._on_status_changed)
        self._client.position_updated.connect(self._on_position_updated)

        self._init_coordinate_systems()

    @staticmethod
    def _resolve_usb_backend(setting: str) -> str:
        """'auto' means d2xx on Windows, vcp elsewhere."""
        if setting == "auto":
            return "d2xx" if sys.platform == "win32" else "vcp"
        return setting

    def _init_coordinate_systems(self) -> None:
        """
        Initialize the machine's coordinate systems to match the
        Ruida controller's ref point model (MACHINE, REF0, REF1).
        """
        m = self._machine
        supported = self.supported_wcs
        existing = m.coordinate_systems

        new_systems = {}
        for name in supported:
            if name in existing:
                new_systems[name] = existing[name]
            else:
                new_systems[name] = CoordinateSystem(name=name)

        m.coordinate_systems = new_systems
        if m.active_wcs not in new_systems:
            default = self.DEFAULT_WCS
            m.active_wcs = default if default in new_systems else supported[0]

        # The controller cannot report its ref point mode, so seed the
        # client's tracked value from the profile. Otherwise the mode
        # poller would push its "MACHINE" placeholder back onto the
        # machine within seconds of connecting.
        if self._client:
            self._client.set_tracked_ref_point_mode(m.active_wcs)

    async def cleanup(self):
        # A held jog key outlives the UI, so release before tearing the
        # transports down.
        self._encoding_epoch = None
        await self.release_all_jog_keys()
        self._keep_running = False
        self._is_connected = False

        if self._connection_task:
            self._connection_task.cancel()
            try:
                await self._connection_task
            except asyncio.CancelledError:
                pass
            self._connection_task = None
        if self._card_info_task:
            self._card_info_task.cancel()
            try:
                await self._card_info_task
            except asyncio.CancelledError:
                pass
            self._card_info_task = None

        if self._ruida_transport:
            self._ruida_transport.status_changed.disconnect(
                self._on_status_changed
            )
        if self._client:
            self._client.state_changed.disconnect(self._on_state_changed)
            self._client.position_updated.disconnect(self._on_position_updated)
            await self._client.disconnect()
        if self._jog_udp_transport:
            await self._jog_udp_transport.disconnect()
        if self._ruida_transport:
            await self._ruida_transport.disconnect()
        self._jog_udp_transport = None
        self._ruida_transport = None
        self._udp_transport = None
        self._client = None
        self._update_connection_status(TransportStatus.DISCONNECTED, "")
        await super().cleanup()

    async def _connect_implementation(self) -> None:
        # USB has no host; its transport finds the device on connect.
        if self._connection != "usb" and not self.host:
            self._update_connection_status(
                TransportStatus.DISCONNECTED, "No host configured"
            )
            return

        if self._connection_task and not self._connection_task.done():
            logger.warning("Connect called with active connection task")
            return

        self._keep_running = True
        self._connection_task = asyncio.create_task(self._connection_loop())

    async def _connection_loop(self) -> None:
        logger.debug("Entering Ruida connection loop")
        last_absent_log: float | None = None
        while self._keep_running:
            absent = False
            self._update_connection_status(TransportStatus.CONNECTING)
            self._is_connected = False

            try:
                if not self._client:
                    raise DriverSetupError("Client not initialized")

                await self._client.connect()

                if self._connection == "usb":
                    answered = await self._usb_handshake()
                else:
                    answered = await self._enq_answered()
                if not answered:
                    self._update_connection_status(
                        TransportStatus.ERROR,
                        _("No response from controller"),
                    )
                    await self._disconnect_transports()
                    self._update_connection_status(TransportStatus.SLEEPING)
                    await asyncio.sleep(self.RECONNECT_INTERVAL)
                    continue

                last_absent_log = None
                self._is_connected = True
                self._update_connection_status(TransportStatus.CONNECTED, "")
                self.state.status = DeviceStatus.IDLE
                self.state_changed.send(self, state=self.state)

                where = (
                    "over USB"
                    if self._connection == "usb"
                    else f"at {self.host}:{self.port}"
                )
                logger.info(
                    f"Connected to Ruida controller {where}",
                    extra=self._log_extra("MACHINE_EVENT"),
                )

                self._card_info_task = asyncio.create_task(
                    self._fetch_card_info(),
                    name="ruida-fetch-card-info",
                )

                last_poll_time = 0.0
                last_ref_poll_time = 0.0
                last_keepalive = asyncio.get_event_loop().time()
                keepalive_misses = 0

                while self._keep_running and self._is_connected:
                    current_time = asyncio.get_event_loop().time()

                    self._poller_idle.clear()
                    try:
                        # The keepalive has to leave on its own schedule.
                        # It used to be sent once, at connect, and never
                        # again: liveness rode entirely on the position
                        # poll, which a job upload suspends. Over both
                        # links it pauses with polling, though: while a
                        # job runs, its own traffic is all that goes out.
                        if self._connection == "usb":
                            # A status read. It pauses with polling: a
                            # job, homing or move owns the wire then and
                            # polls status itself.
                            if (
                                not self._suppress_polling
                                and current_time - last_keepalive
                                >= self.USB_KEEPALIVE_INTERVAL
                            ):
                                status = await self._client._read_memory_wait(
                                    self.MACHINE_STATUS_ADDRESS,
                                    timeout=self.CONNECTION_TIMEOUT,
                                )
                                last_keepalive = (
                                    asyncio.get_event_loop().time()
                                )
                                if status is not None:
                                    keepalive_misses = 0
                                else:
                                    keepalive_misses += 1
                                if (
                                    keepalive_misses
                                    >= self.USB_KEEPALIVE_MISS_LIMIT
                                ):
                                    logger.warning(
                                        f"Controller missed "
                                        f"{keepalive_misses} status reads "
                                        f"in a row, reconnecting",
                                        extra=self._log_extra("MACHINE_EVENT"),
                                    )
                                    self._is_connected = False
                                    await self._disconnect_transports()
                                    break
                        elif (
                            not self._suppress_polling
                            and current_time - last_keepalive
                            >= self.KEEPALIVE_INTERVAL
                        ):
                            await self._client.keep_alive()
                            last_keepalive = current_time

                        if (
                            not self._suppress_polling
                            and current_time - last_poll_time
                            >= self.POSITION_POLL_INTERVAL
                        ):
                            # The poll is its own liveness proof: it waits
                            # on the reply to the register it asked for,
                            # not on "some packet arrived", which any
                            # unrelated ack used to satisfy.
                            if not await self._poll_position():
                                logger.warning(
                                    "Controller stopped responding, "
                                    "reconnecting",
                                    extra=self._log_extra("MACHINE_EVENT"),
                                )
                                self._is_connected = False
                                await self._disconnect_transports()
                                break
                            last_poll_time = asyncio.get_event_loop().time()

                        if (
                            not self._suppress_polling
                            and current_time - last_ref_poll_time >= 2.0
                        ):
                            await self._poll_ref_point_mode()
                            last_ref_poll_time = current_time
                    finally:
                        self._poller_idle.set()

                    await asyncio.sleep(self.LOOP_TICK_INTERVAL)

            except asyncio.CancelledError:
                logger.debug("Connection loop cancelled")
                await self._disconnect_transports()
                raise
            except Exception as e:  # noqa: BLE001 - connection loop boundary
                # No (matching) USB device: the transport's open says
                # so. A busy port or a failed reset is not "absent".
                absent = self._connection == "usb" and isinstance(
                    e, UsbDeviceAbsentError
                )
                now = time.monotonic()
                if not absent:
                    logger.error(f"Connection error: {e}")
                elif (
                    last_absent_log is None
                    or now - last_absent_log >= self.USB_ABSENT_LOG_INTERVAL
                ):
                    last_absent_log = now
                    logger.error(f"Connection error: {e}")
                self._update_connection_status(TransportStatus.ERROR, str(e))
                await self._disconnect_transports()

            if self._keep_running:
                self._update_connection_status(TransportStatus.SLEEPING)
                await asyncio.sleep(
                    self.USB_ABSENT_RETRY_INTERVAL
                    if absent
                    else self.RECONNECT_INTERVAL
                )

        logger.debug("Exiting Ruida connection loop")

    async def _enq_answered(self) -> bool:
        """The UDP connection check: an ENQ, answered by anything."""
        self._response_received.clear()
        await self._client.keep_alive()
        try:
            await asyncio.wait_for(
                self._response_received.wait(),
                timeout=self.CONNECTION_TIMEOUT,
            )
        except asyncio.TimeoutError:
            return False
        return True

    async def _usb_handshake(self) -> bool:
        """
        The USB connection check: a card-ID read, answered by its
        DA 01 reply or a bare ACK (RuidaClient.usb_handshake).
        """
        try:
            card_id = await self._client.usb_handshake(
                timeout=self.USB_HANDSHAKE_TIMEOUT
            )
        except asyncio.TimeoutError:
            self._usb_handshake_ok = False
            return False
        self._usb_handshake_ok = True
        if card_id is not None:
            self._card_id = card_id
        return True

    async def _disconnect_transports(self) -> None:
        # Last chance to stop a held jog key; the socket may already be
        # dead, which release_all_jog_keys tolerates. A job still being
        # encoded ends here too: a Start must not outlive its link.
        self._encoding_epoch = None
        await self.release_all_jog_keys()
        # A reconnect must not inherit a position from before the gap.
        self._last_known_pos = None
        if self._client:
            try:
                await self._client.disconnect()
            except OSError as e:
                logger.debug(f"Error disconnecting client: {e}")
        if self._jog_udp_transport:
            try:
                await self._jog_udp_transport.disconnect()
            except OSError as e:
                logger.debug(f"Error disconnecting jog transport: {e}")
        if self._ruida_transport:
            try:
                await self._ruida_transport.disconnect()
            except OSError as e:
                logger.debug(f"Error disconnecting ruida transport: {e}")

    async def _poll_position(self) -> bool:
        """
        Poll the current position, waiting for the reply.

        Returns whether the controller answered. Going through
        read_position rather than the fire-and-forget get_position
        gives every reply an owner, so an interactive read can no
        longer be answered by the poller's request.
        """
        if not self._client or not self._is_connected:
            return True

        try:
            logger.debug("Polling position from controller")
            pos = await self._client.read_position(
                timeout=self._response_timeout
            )
            if pos is None:
                return False
            self._set_known_pos(pos)
            await self._client._read_memory_wait(
                0x0441, timeout=self._response_timeout
            )
            return True
        except (OSError, asyncio.TimeoutError) as e:
            logger.debug(f"Error polling position: {e}")
            return False

    async def _poll_ref_point_mode(self) -> None:
        """Poll current ref point mode from controller."""
        if not self._client or not self._is_connected:
            return

        try:
            mode = await self._client.get_ref_point_mode()
            if mode and mode != self._machine.active_wcs:
                logger.debug(f"Ref point mode changed: {mode}")
                self._machine.set_active_wcs(mode)
        except (OSError, asyncio.TimeoutError) as e:
            logger.debug(f"Error polling ref point mode: {e}")

    async def run(
        self,
        encoded: EncodedOutput,
        doc: "Doc",
        ops: "Ops",
        on_command_done: Callable[[int], None | Awaitable[None]] | None = None,
    ) -> None:
        # The pipeline rebuilds EncodedOutput from
        # EncodeOutput.MachineCode, which carries only text and op_map,
        # so encoded.driver_data never reaches the driver. Build the
        # blob from ops here; encoded serves UI progress mapping only.
        op_map = encoded.op_map
        num_ops = op_map.op_count if op_map else 0
        # Go Scale, a jog, a home or a focus owns the head. A job
        # started now would pre-move from wherever the head is and
        # interleave with that motion; before Go Scale left the job
        # path, MachineCmd's one-job rule refused it the same way.
        if self._jog_busy or self._job_running:
            raise RuntimeError(
                _("the machine is busy; wait for it to stop, or press Stop")
            )
        # Every stop bumps the epoch, so a Stop from here on -- during
        # the encoding, the pre-move, the settle below or the upload --
        # ends it. A large job takes a while to encode: in a thread, so
        # that a Stop gets its turn meanwhile, and with the interlock
        # held, so that nothing else moves the head.
        epoch = self._frame_epoch
        self._encoding_epoch = epoch
        try:
            with self._head_taken():
                blob = await asyncio.to_thread(
                    build_rd_bytes, ops, self._machine, doc
                )
        finally:
            if self._encoding_epoch == epoch:
                self._encoding_epoch = None

        logger.info(
            f"Job encoded: {num_ops} ops, {len(blob)} bytes",
            extra=self._log_extra("USER_COMMAND"),
        )

        if not blob or not self._client:
            reason = (
                "ops produced no machine commands"
                if not blob
                else "no client connection"
            )
            logger.warning(
                f"Job not sent: {reason}",
                extra=self._log_extra("USER_COMMAND"),
            )
            await self._report_ops_done(on_command_done, 0, num_ops)
            self.job_finished.send(self)
            return

        self._dump_job_blob(blob)

        stopped = self._frame_epoch != epoch
        if stopped or not await self._move_to_start_corner(ops, epoch):
            await self._report_ops_done(on_command_done, 0, num_ops)
            self.job_finished.send(self)
            return

        self._job_running = True
        try:
            with self._polling_suspended():
                # The proven sender had no concurrent traffic:
                # keepalive and position polling stay suspended for
                # the whole send and until the job-running bit
                # clears. Position reads interleaved with a running
                # job have locked the controller up, so a poll
                # already on the wire finishes before the first chunk.
                try:
                    await asyncio.wait_for(
                        self._poller_idle.wait(), self.POLL_DRAIN_TIMEOUT
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        "A background poll is still waiting on the "
                        "controller; sending the job anyway",
                        extra=self._log_extra("USER_COMMAND"),
                    )
                await asyncio.sleep(0.2)
                if self._connection == "usb":
                    sent = await self._client.stream_job(
                        blob,
                        should_stop=lambda: self._frame_epoch != epoch,
                        on_start=self._log_send_start,
                    )
                else:
                    sent = await self._client.send_job(
                        blob,
                        on_start=self._log_send_start,
                        on_chunk=self._log_chunk_acked,
                        should_stop=lambda: self._frame_epoch != epoch,
                    )
                if sent:
                    logger.info(
                        "Upload complete, waiting for job to finish",
                        extra=self._log_extra("USER_COMMAND"),
                    )
                    await self._report_ops_done(on_command_done, 0, num_ops)
                    await self._wait_for_job_completion()
        finally:
            self._job_running = False
            self._last_known_pos = None

        # Nothing read the head while the job ran: one read resyncs
        # it, still suspended so the poller does not overlap it. A
        # failed read leaves the position unknown.
        if self._client:
            with self._polling_suspended():
                try:
                    self._set_known_pos(await self._client.read_position())
                except (OSError, RuntimeError, asyncio.TimeoutError) as e:
                    logger.debug(f"Position read after the job failed: {e}")

        if sent:
            logger.info("Job finished", extra=self._log_extra("USER_COMMAND"))
        else:
            logger.info(
                "Job stopped during upload",
                extra=self._log_extra("USER_COMMAND"),
            )
        self.job_finished.send(self)

    def _dump_job_blob(self, blob: bytes) -> None:
        """
        Write the blob about to be sent to a temp file, so every run
        leaves a diagnostic artifact identical to the transmission.
        """
        path = Path(tempfile.gettempdir()) / "swiftcut_last_job.rd"
        try:
            path.write_bytes(blob)
        except OSError as err:
            logger.warning(f"Could not write job dump to {path}: {err}")
            return
        logger.info(
            f"Job blob written to {path}",
            extra=self._log_extra("USER_COMMAND"),
        )

    def _log_send_start(self, total_bytes: int, chunk_count: int) -> None:
        logger.info(
            f"Sending {total_bytes} bytes in {chunk_count} chunks",
            extra=self._log_extra("USER_COMMAND"),
        )

    def _log_chunk_acked(
        self, index: int, count: int, size: int, attempts: int
    ) -> None:
        logger.info(
            f"chunk {index}/{count} acked, {size} bytes, "
            f"{attempts} attempt(s)",
            extra=self._log_extra("USER_COMMAND"),
        )

    async def _report_ops_done(
        self,
        on_command_done: Callable[[int], None | Awaitable[None]] | None,
        start: int,
        end: int,
    ) -> None:
        if on_command_done is None:
            return
        for op_index in range(start, end):
            result = on_command_done(op_index)
            if inspect.isawaitable(result):
                await result

    async def _wait_for_status_idle(self, what: str) -> bool:
        """
        Poll machine status until the job-running bit clears.

        Returns whether the machine was seen idle; False says only that
        nobody knows.

        Gives up after STATUS_MISS_LIMIT consecutive unanswered reads.
        A UDP socket stays "connected" when the controller is
        unplugged -- nothing fails a send and no reply ever comes --
        so waiting on is_connected alone hangs forever, and the run
        that is holding the polling suspension can never notice
        either.
        """
        misses = 0
        while self._client and self._client.is_connected:
            status = await self._client._read_memory_wait(
                self.MACHINE_STATUS_ADDRESS
            )
            if status is None:
                misses += 1
                if misses >= self.STATUS_MISS_LIMIT:
                    logger.warning(
                        f"Controller stopped answering status; "
                        f"abandoning the {what} wait",
                        extra=self._log_extra("MACHINE_EVENT"),
                    )
                    return False
            else:
                misses = 0
                if not status & self.STATUS_JOB_RUNNING_BIT:
                    return True
            await asyncio.sleep(self.STATUS_POLL_INTERVAL)
        return False

    async def _wait_for_job_completion(self) -> None:
        await self._wait_for_status_idle("job")

    async def run_raw(self, machine_code: str) -> None:
        """
        Ruida controllers use binary protocol, not text-based machine code.

        This method logs a warning and does nothing. Use run() with
        properly encoded Ruida binary data instead.
        """
        if machine_code and machine_code.strip():
            logger.warning(
                "Ruida controllers do not support text-based machine code. "
                "Use run() with EncodedOutput instead."
            )
        self.job_finished.send(self)

    async def set_hold(self, hold: bool = True) -> None:
        assert self._client
        if hold:
            await self._client.pause_process()
        else:
            await self._client.resume_process()

    async def cancel(self) -> None:
        """
        Stop whatever this driver started: job, start-corner move, or jog.

        The red Stop button is the one control the user reaches for
        when anything is moving, so it cannot be a job-only command.
        Bumping the frame epoch aborts a start-corner move and ends a
        job upload after its chunk in flight, dropping the held
        keys stops a release from restarting a hold, and
        _stop_jog_motion sends the same D8 01 a job cancel used to --
        once, after the stream lets go of the wire.
        """
        assert self._client
        self._frame_epoch += 1
        self._jog_keys_down.clear()
        await self._stop_jog_motion()

    def can_home(self, axis: Axis | None = None) -> bool:
        return True

    async def home(self, axes: Axis | None = None) -> None:
        """
        Home the axes, then park the head at the bed's top-left corner.

        Ignored while a job or any interactive motion is in flight, like
        jog(): the panel's button stays enabled then.
        """
        assert self._client
        if self._jog_busy or self._job_running:
            logger.info(
                "Home ignored: the machine is busy",
                extra=self._log_extra("USER_COMMAND"),
            )
            return
        if axes is None:
            logger.info("Home All", extra=self._log_extra("MACHINE_EVENT"))
            home_xy = True
            home_z = False
        else:
            cmd_parts = []
            home_xy = bool(axes & (Axis.X | Axis.Y))
            home_z = bool(axes & Axis.Z)
            if home_xy:
                cmd_parts.append("XY")
            if home_z:
                cmd_parts.append("Z")
            cmd_name = f"Home {'/'.join(cmd_parts)}"
            logger.info(cmd_name, extra=self._log_extra("MACHINE_EVENT"))

        epoch = self._frame_epoch
        self._response_timeout = self.HOMING_TIMEOUT
        try:
            with self._head_taken(), self._polling_suspended():
                await self._set_max_travel_speed()
                # A Stop pressed meanwhile is the last word.
                if home_xy and self._frame_epoch == epoch:
                    await self._client.home_xy()
                if home_z and self._frame_epoch == epoch:
                    await self._client.home_z()
                # Homing is over when the machine reports itself idle.
                # Reading Current X only reports where the head is,
                # which the background poller answers within half a
                # second whether or not the cycle has finished.
                homed = await self._wait_for_status_idle("home")
                # The head is at the switches it just found, not where
                # the cache last saw it, and the park below needs a
                # real origin rather than a remembered one.
                self._last_known_pos = None
                # A homing nobody saw end may still be under way, and
                # an absolute move must not go into it.
                if home_xy and homed:
                    await self._park_after_home(epoch)
        finally:
            self._response_timeout = self.CONNECTION_TIMEOUT
            self._last_known_pos = None

    async def _park_after_home(self, epoch: int) -> None:
        """
        Rapid to the bed's top-left corner after a physical home.

        D8 2A carries no coordinates: it is a seek to the X and Y limit
        switches, so where it stops is a fact about this machine's
        wiring, not about any coordinate mapping the application
        controls. Nothing on the home path reads reverse_x_axis,
        reverse_y_axis or origin, so there is no mapping here to fix --
        the head has to be driven somewhere afterwards instead. See
        docs/process-ordering-audit.md PRO-08.

        The move runs at the speed the jog panel shows, through
        _set_travel_speed, the one place mm/min becomes um/s, and
        _jog_move_to, the one place an absolute target is sent. It
        holds the busy interlock it was given and watches the frame
        epoch, so the Stop button abandons it like any other motion.
        """
        assert self._client
        if self._frame_epoch != epoch:
            logger.info(
                "Home park cancelled",
                extra=self._log_extra("USER_COMMAND"),
            )
            return

        target = self._top_left_corner()
        logger.info(
            f"Home: parking at the top-left corner "
            f"({target[0] / 1000:.1f}, {target[1] / 1000:.1f}) mm at "
            f"{self._jog_speed_mm_min} mm/min",
            extra=self._log_extra("MACHINE_EVENT"),
        )
        await self._set_travel_speed(self._jog_speed_mm_min)
        await self._jog_move_to(*target, epoch)

    def can_focus_z(self) -> bool:
        return True

    async def focus_z(self) -> None:
        """
        Run the controller's Z focus (D8 2E) and wait until it is idle.

        Ignored while a job or any interactive motion is in flight, like
        jog(). Otherwise it runs the way home() does: it holds the busy
        interlock until the machine reports itself idle, and Stop ends
        it with D8 01. What D8 2E moves is not known here, so the cached
        position is dropped afterwards, as it is after a home.

        UNVERIFIED on hardware: see RuidaClient.focus_z.
        """
        assert self._client
        if self._jog_busy or self._job_running:
            logger.info(
                "Focus Z ignored: the machine is busy",
                extra=self._log_extra("USER_COMMAND"),
            )
            return
        logger.info("Focus Z", extra=self._log_extra("MACHINE_EVENT"))
        self._response_timeout = self.HOMING_TIMEOUT
        try:
            with self._head_taken(), self._polling_suspended():
                await self._client.focus_z()
                await self._wait_for_status_idle("focus")
        finally:
            self._response_timeout = self.CONNECTION_TIMEOUT
            self._last_known_pos = None

    def _top_left_corner(self) -> tuple[int, int]:
        """
        The bed's top-left corner in machine micrometres.

        Which end of each axis that is comes from the jog panel's
        mapping, MachinePanel.calculate_jog -- the arrow keys' own answer
        to "which way is west/north" -- so the park and a jog agree and
        no second axis mapping is introduced here. The corner is inset
        by the margin a held jog stops at, so the park never drives
        into a hard stop.
        """
        # Imported here, not at module scope: machine.py imports this
        # package for get_driver_cls, which is why Machine itself is
        # only a TYPE_CHECKING name above.
        from ...models.machine import JogDirection

        margin_um = int(self.JOG_LIMIT_MARGIN_MM * 1000)
        corner: dict[Axis, int] = {}
        for direction in (JogDirection.WEST, JogDirection.NORTH):
            deltas = self._machine.panel.calculate_jog(direction, 1.0)
            for axis, delta in deltas.items():
                low, high = self._axis_range("x" if axis is Axis.X else "y")
                corner[axis] = low + margin_um
                if delta > 0:
                    corner[axis] = high - margin_um
        return corner[Axis.X], corner[Axis.Y]

    def _log_start_corner_premove(self, x_um: int, y_um: int) -> None:
        """Say where the start corner sends the head, in mm."""
        logger.info(
            f"Start corner {self._machine.start_corner.value}: head -> "
            f"({x_um / 1000:.1f}, {y_um / 1000:.1f})",
            extra=self._log_extra("USER_COMMAND"),
        )

    async def _move_to_start_corner(self, ops: "Ops", epoch: int) -> bool:
        """
        Rapid the head to the corner the job about to run starts at.

        Returns whether the job may go ahead. The move is the same
        D9 10 primitive a jog uses, and it is waited out before the
        job is sent: a job that started while the head was still
        travelling would cut its way to the corner.

        The default corner needs no move, so a profile that never
        touched the setting never reads a position here. When one is
        needed and the position cannot be established, the job is
        refused rather than run in the wrong place -- every D9 10 is
        an absolute target, so a guessed origin is a full-bed
        traverse. A move that was stopped, or never arrived, refuses
        the job too: the head is not on the corner.
        """
        assert self._client
        dx_mm, dy_mm = self._machine.panel.start_corner_offset(
            self._machine.start_corner, *_job_size_mm(ops)
        )
        dx_um, dy_um = int(dx_mm * 1000), int(dy_mm * 1000)
        if not (dx_um or dy_um):
            return True

        with self._head_taken(), self._polling_suspended():
            origin = await self._jog_origin()
            if origin is None:
                logger.warning(
                    "Job not sent: the head position is unknown, so "
                    "the start corner cannot be honoured",
                    extra=self._log_extra("USER_COMMAND"),
                )
                return False
            target_x = origin[0] + dx_um
            target_y = origin[1] + dy_um
            self._log_start_corner_premove(target_x, target_y)
            await self._set_travel_speed(self._jog_speed_mm_min)
            target = await self._jog_move_to(target_x, target_y, epoch)
            arrived = await self._wait_for_frame_corner(*target, epoch=epoch)
        if not arrived or self._frame_epoch != epoch:
            logger.info(
                "Job not sent: the start-corner move was stopped",
                extra=self._log_extra("USER_COMMAND"),
            )
            return False
        return True

    async def _wait_for_frame_corner(
        self,
        target_x: int,
        target_y: int,
        epoch: int,
    ) -> bool:
        """
        Poll the head position until it reaches a corner; False if a
        stop or the time limit came first.

        Args:
            target_x: Corner X in micrometers, absolute.
            target_y: Corner Y in micrometers, absolute.
            epoch: The frame epoch this move was started under.
        """
        assert self._client
        deadline = asyncio.get_event_loop().time() + self.FRAME_CORNER_TIMEOUT
        while asyncio.get_event_loop().time() < deadline:
            if self._frame_epoch != epoch:
                return False
            pos = self._from_controller(await self._client.read_position())
            if pos is not None:
                self._last_known_pos = pos
                if (
                    abs(pos[0] - target_x) <= self.FRAME_CORNER_TOLERANCE_UM
                    and abs(pos[1] - target_y)
                    <= self.FRAME_CORNER_TOLERANCE_UM
                ):
                    return True
            await asyncio.sleep(self.FRAME_POLL_INTERVAL)

        logger.warning(
            f"Start corner ({target_x}, {target_y}) um not reached "
            f"within {self.FRAME_CORNER_TIMEOUT}s, abandoning the move",
            extra=self._log_extra("USER_COMMAND"),
        )
        return False

    async def go_scale(self, width: float, height: float, speed: int) -> None:
        """
        Trace the job's outline with rapids: Go Scale.

        No job: one C9 02 at the given speed, then five D9 10 moves,
        each waited out on the polled position. Without D8 00 the door
        interlock does not apply, and with no cut opcode the laser
        cannot fire. The outline is the one Start would cut: anchored
        where _move_to_start_corner puts the job, from the same
        start_corner_offset. The loop starts and ends on the start
        corner the head is parked on, so a Start afterwards cuts
        inside the traced outline.

        Ignored while a job or any interactive motion is in flight.
        Stop ends it like a jog: D8 01 and a position resync.

        Args:
            width: The job's native X extent in mm.
            height: The job's native Y extent in mm.
            speed: Travel speed in mm/min, the jog panel's.
        """
        assert self._client
        if self._jog_busy or self._job_running:
            logger.info(
                "Go Scale ignored: the machine is busy",
                extra=self._log_extra("USER_COMMAND"),
            )
            return
        dx_mm, dy_mm = self._machine.panel.start_corner_offset(
            self._machine.start_corner, width, height
        )
        width_um, height_um = int(width * 1000), int(height * 1000)

        epoch = self._frame_epoch
        with self._head_taken(), self._polling_suspended():
            head = self._from_controller(await self._client.read_position())
            if head is None:
                logger.warning(
                    "Go Scale not run: the head position is unknown",
                    extra=self._log_extra("USER_COMMAND"),
                )
                return
            self._last_known_pos = head
            # The job grows from its anchor toward +X and +Y, and
            # the head is on one corner of that box.
            anchor_x = head[0] + int(dx_mm * 1000)
            anchor_y = head[1] + int(dy_mm * 1000)
            far_x = anchor_x
            if far_x == head[0]:
                far_x += width_um
            far_y = anchor_y
            if far_y == head[1]:
                far_y += height_um
            corners = [
                head,
                (far_x, head[1]),
                (far_x, far_y),
                (head[0], far_y),
                head,
            ]
            logger.info(
                f"Go Scale: {width:.1f} x {height:.1f} mm from "
                f"({head[0] / 1000:.1f}, {head[1] / 1000:.1f}) at "
                f"{speed} mm/min",
                extra=self._log_extra("USER_COMMAND"),
            )
            await self._set_travel_speed(speed)
            for corner in corners:
                if self._frame_epoch != epoch:
                    break
                target = await self._jog_move_to(*corner, epoch)
                await self._wait_for_scale_corner(target, epoch)
        if self._frame_epoch != epoch:
            logger.info(
                "Go Scale stopped", extra=self._log_extra("USER_COMMAND")
            )

    async def _wait_for_scale_corner(
        self, target: tuple[int, int], epoch: int
    ) -> None:
        """
        Poll until the head is on a Go Scale corner, or give up.

        A corner not reached within SCALE_CORNER_TIMEOUT is logged and
        the trace goes on to the next one: every target is absolute,
        so the next move does not build on this one. A stop ends the
        wait at once.
        """
        assert self._client
        deadline = asyncio.get_event_loop().time() + self.SCALE_CORNER_TIMEOUT
        while asyncio.get_event_loop().time() < deadline:
            if self._frame_epoch != epoch:
                return
            pos = self._from_controller(await self._client.read_position())
            if pos is not None:
                self._last_known_pos = pos
                if (
                    abs(pos[0] - target[0]) <= self.SCALE_CORNER_TOLERANCE_UM
                    and abs(pos[1] - target[1])
                    <= self.SCALE_CORNER_TOLERANCE_UM
                ):
                    return
            await asyncio.sleep(self.FRAME_POLL_INTERVAL)
        logger.warning(
            f"Go Scale corner ({target[0]}, {target[1]}) um not reached "
            f"within {self.SCALE_CORNER_TIMEOUT}s",
            extra=self._log_extra("USER_COMMAND"),
        )

    async def move_to(self, pos_x: float, pos_y: float) -> None:
        """
        Send the head to a place and wait for it to land, like jog().

        Ignored while a job or any interactive motion is in flight. A
        Start pressed on the way is refused by the interlock: a job is
        cut from where the head is, which would be a point on the way.
        """
        assert self._client
        if self._jog_busy or self._job_running:
            logger.info(
                "Move To ignored: the machine is busy",
                extra=self._log_extra("USER_COMMAND"),
            )
            return
        logger.info(
            f"move_to x={pos_x:.2f} y={pos_y:.2f}",
            extra=self._log_extra("MACHINE_EVENT"),
        )
        x_um = int(pos_x * 1000)
        y_um = int(pos_y * 1000)
        epoch = self._frame_epoch
        # An unknown start is taken as the far end of the travel, which
        # only makes the wait below longer.
        start = self._last_known_pos or (
            x_um + sum(map(abs, self._axis_range("x"))),
            y_um + sum(map(abs, self._axis_range("y"))),
        )
        with self._head_taken():
            await self._rapid_move_to(x_um, y_um, epoch)
            await self._wait_for_jog_settled(
                start,
                (x_um, y_um),
                self._machine.max_travel_speed or self.DEFAULT_TRAVEL_SPEED,
                epoch,
            )

    async def _set_travel_speed(self, speed_mm_min: float) -> None:
        """
        Stream C9 02 at a speed given in mm/min.

        This is the only place the application's mm/min meets the
        controller's um/s: every interactive path goes through here so
        the conversion has exactly one home.
        """
        assert self._client
        await self._client.set_travel_speed(int(speed_mm_min * 1000 / 60))

    async def _set_max_travel_speed(self) -> None:
        """Stream C9 02 at the profile's max travel speed."""
        await self._set_travel_speed(
            self._machine.max_travel_speed or self.DEFAULT_TRAVEL_SPEED
        )

    async def _rapid_move_to(
        self, target_x: int, target_y: int, epoch: int
    ) -> None:
        """Not clamped; dropped after a stop, like _jog_move_to."""
        assert self._client
        await self._set_max_travel_speed()
        if self._frame_epoch != epoch:
            return
        await self._client.rapid_move_xy(
            *self._to_controller(target_x, target_y)
        )
        self._last_known_pos = (target_x, target_y)

    async def select_tool(self, tool_number: int) -> None:
        pass

    async def read_settings(self) -> None:
        await asyncio.sleep(0)
        self.settings_read.send(self, settings=[])

    def get_setting_vars(self) -> list["VarSet"]:
        return [VarSet(title=_("No settings"))]

    async def write_setting(self, key: str, value: Any) -> None:
        pass

    async def clear_alarm(self) -> None:
        """
        Nothing to clear: this driver models no alarm state.

        It used to send D8 01 Stop Process, byte-identical to
        cancel(), so a "clear alarm" quietly aborted whatever was
        running. Stopping belongs to cancel().
        """
        logger.debug("Ruida reports no alarm state; nothing to clear")

    async def set_power(self, head: "Laser", percent: float) -> None:
        assert self._client
        power_percent = percent * 100
        laser_num = head.tool_number + 1
        await self._client.set_power_immediate(laser_num, power_percent)

    async def set_focus_power(self, head: "Laser", percent: float) -> None:
        await self.set_power(head, percent)

    def can_jog(self, axis: Axis | None = None) -> bool:
        """
        Z is not implemented here, so it is not advertised.

        Both jog paths speak only X and Y; a Z delta used to be
        converted and then dropped, which left the panel offering a
        button that did nothing but pin the busy interlock.
        """
        if axis is None:
            return True
        return not bool(axis & Axis.Z)

    def can_hold_jog(self) -> bool:
        return True

    async def jog_key_down(self, axis: str, direction: int) -> None:
        """
        Start a continuous jog, or steer the one already running.

        The first key down starts the hold sequence (_hold_jog): short
        moves, each at most one step past the last polled position. A
        key that joins a hold already running -- the two halves of a
        diagonal button arrive as separate presses -- only changes the
        direction of the next move, so one move at most is outstanding
        and nothing queues up behind the finger.

        Ignored while a single-step jog, a start-corner move or a job
        is running.
        """
        assert self._client
        key = (axis.lower(), direction)
        if key[0] not in ("x", "y"):
            logger.debug(f"Jog key ignored, axis not supported: {key[0]}")
            return
        if key in self._jog_keys_down:
            return
        holding = bool(self._jog_keys_down)
        if self._job_running or (self._jog_busy and not holding):
            return

        self._jog_keys_down.add(key)
        logger.debug(f"Jog key down: {key[0]}{direction:+d}")
        if not holding:
            self._jog_busy = True
            self._hold_task = asyncio.create_task(
                self._hold_jog(self._frame_epoch), name="ruida-hold-jog"
            )

    async def jog_key_up(self, axis: str, direction: int) -> None:
        """
        Let go of a held key.

        The last key let go ends the hold: _stop_jog_motion waits the
        sequence out before its next move, then sends D8 01 and
        resyncs. One half of a diagonal let go only steers the next
        move along the axis still held.
        """
        key = (axis.lower(), direction)
        if key not in self._jog_keys_down:
            return
        self._jog_keys_down.discard(key)
        logger.debug(f"Jog key up: {key[0]}{direction:+d}")
        if not self._jog_keys_down:
            await self._stop_jog_motion()

    async def release_all_jog_keys(self) -> None:
        keys = sorted(self._jog_keys_down)
        self._jog_keys_down.clear()
        if keys:
            logger.info(
                f"Releasing {len(keys)} held jog key(s)",
                extra=self._log_extra("MACHINE_EVENT"),
            )
        encoding = self._encoding_epoch == self._frame_epoch
        if keys or (self._jog_busy and not encoding):
            await self._stop_jog_motion()

    async def _stop_jog_motion(self) -> None:
        """
        Halt whatever is moving and resync the cached position.

        A hold sequence is waited out first: the epoch bump ends it
        before its next move, so the stop follows its last one. It is
        waited for, not cancelled: a send cut off mid-write would free
        the client's lock while the bytes are still going out. The
        stop then goes out so the head is already braking while the
        position read is in flight; whatever comes back is where the
        head actually ended up. A read that fails leaves the cache
        empty rather than holding the target the head was only ever
        commanded toward -- an unknown position is recoverable, a
        confident wrong one is not.

        Bumping the frame epoch makes this the single halt for every
        kind of interactive motion: a start-corner move or a hold
        running concurrently sees the change and abandons itself.

        HARDWARE NOTE: nothing in this repository confirms that D8 01
        halts an interactive D9 10 rapid (MOTION_AUDIT.md MOT-05), and
        a hold no longer depends on it: every hold move ends at most
        one step past the last polled position (_hold_jog), so a
        release stops the head within that step even if D8 01 does
        nothing. It is still sent as a courtesy. A single step, a
        start-corner move or a Go Scale corner is one finite move the
        user asked for; nothing follows it after a stop, but without a
        brake it runs to its own end.
        """
        self._frame_epoch += 1
        # Held until it is over, so that no motion starts before the last
        # position read and is then taken for one that was stopped.
        with self._head_taken():
            hold = self._hold_task
            if hold is not None and hold is not asyncio.current_task():
                await asyncio.wait([hold])
            if not self._client:
                return
            try:
                await self._client.stop_process()
                self._set_known_pos(await self._client.read_position())
            except (OSError, RuntimeError) as e:
                logger.warning(f"Jog stop failed: {e}")
                self._set_known_pos(None)

    async def _hold_jog(self, epoch: int) -> None:
        """
        Drive the held keys as a chain of short moves until let go.

        Each move is a D9 10 to the last polled position plus one step
        along every held axis (_hold_step_target). The next one goes
        out only once a poll shows the previous one nearly consumed,
        within half a step of its target, and it is computed from that
        poll, never from the previous target. So one move at most is
        outstanding, and wherever a release finds the head it has at
        most one step left to run, braked by D8 01 or not.

        The step is the distance the jog speed covers in
        JOG_HOLD_STEP_TIME, clamped to JOG_HOLD_STEP_MIN_UM ..
        JOG_HOLD_STEP_MAX_UM. Background polling is suspended for the
        whole hold, so the poller sends no reads of its own meanwhile;
        one already in flight may finish alongside the first read,
        whose reply still reaches the right reader. The sequence ends
        once the keys are empty or the frame epoch it started under has
        moved; whoever moved it stops the head. Anything else that ends
        it, a failed position read or send included, ends it with a
        stop of its own: it never moves blind, and never leaves the
        busy interlock up.
        """
        step_um = max(
            self.JOG_HOLD_STEP_MIN_UM,
            min(
                int(
                    self._jog_speed_mm_min
                    / 60
                    * self.JOG_HOLD_STEP_TIME
                    * 1000
                ),
                self.JOG_HOLD_STEP_MAX_UM,
            ),
        )
        with self._polling_suspended():
            try:
                await self._hold_moves(epoch, step_um)
            except (OSError, RuntimeError) as e:
                logger.warning(f"Hold jog failed: {e}")
            finally:
                if self._frame_epoch == epoch:
                    # Nothing stopped the hold; it ended itself.
                    self._jog_keys_down.clear()
                    await self._stop_jog_motion()

    async def _hold_moves(self, epoch: int, step_um: int) -> None:
        """The hold's poll-and-move loop; returns once released or blind."""

        def held() -> dict[str, int] | None:
            """The held directions, or None once the hold is over."""
            if self._frame_epoch != epoch:
                return None
            return self._held_deltas()

        if not held():
            return
        assert self._client
        await self._set_travel_speed(self._jog_speed_mm_min)
        target: tuple[int, int] | None = None
        while held():
            pos = self._from_controller(await self._client.read_position())
            deltas = held()
            if not deltas:
                return
            if pos is None:
                logger.warning(
                    "Hold jog stopped: the head position is unknown",
                    extra=self._log_extra("USER_COMMAND"),
                )
                return
            self._last_known_pos = pos
            if target is None or (
                max(abs(pos[0] - target[0]), abs(pos[1] - target[1]))
                <= step_um // 2
            ):
                step_target = self._hold_step_target(pos, deltas, step_um)
                target = None
                if step_target != pos:
                    target = await self._jog_move_to(*step_target, epoch)
            await asyncio.sleep(self.JOG_SETTLE_POLL_INTERVAL)

    def _hold_step_target(
        self, pos: tuple[int, int], deltas: dict[str, int], step_um: int
    ) -> tuple[int, int]:
        """
        One step on from pos along every held axis.

        Never past the bed limit less JOG_LIMIT_MARGIN_MM: an axis
        already there, or not held, stays where it is.
        """
        margin_um = int(self.JOG_LIMIT_MARGIN_MM * 1000)
        target = []
        for i, name in enumerate(("x", "y")):
            direction = deltas[name]
            limit = self._axis_limit(
                pos[i], direction, self._axis_range(name), margin_um
            )
            if direction > 0:
                target.append(min(pos[i] + step_um, limit))
            elif direction < 0:
                target.append(max(pos[i] - step_um, limit))
            else:
                target.append(pos[i])
        return target[0], target[1]

    def _held_deltas(self) -> dict[str, int] | None:
        """The summed direction per axis, or None when nothing is held."""
        deltas = {"x": 0, "y": 0}
        for axis, direction in self._jog_keys_down:
            if axis in deltas:
                deltas[axis] += direction
        if not (deltas["x"] or deltas["y"]):
            return None
        return deltas

    def _axis_range(self, axis: str) -> tuple[int, int]:
        """
        The travel an axis has, in micrometres, in machine space.

        A reversed axis runs from -extent to 0 rather than 0 to
        extent, which is the same convention Machine.get_soft_limits
        uses, so the driver has to speak it too.
        """
        width_mm, height_mm = self._machine.axis_extents
        if axis == "x":
            extent_um = int(width_mm * 1000)
            reversed_axis = self._machine.reverse_x_axis
        else:
            extent_um = int(height_mm * 1000)
            reversed_axis = self._machine.reverse_y_axis
        if reversed_axis:
            return -extent_um, 0
        return 0, extent_um

    def _to_controller(self, x_um: int, y_um: int) -> tuple[int, int]:
        """Machine-space micrometres as the controller counts them."""
        return (
            -x_um if self._machine.reverse_x_axis else x_um,
            -y_um if self._machine.reverse_y_axis else y_um,
        )

    def _axis_um_from_controller(self, axis: str, value_um: int) -> int:
        """One controller reading in the profile's own machine space."""
        if axis == "x" and self._machine.reverse_x_axis:
            return -value_um
        if axis == "y" and self._machine.reverse_y_axis:
            return -value_um
        return value_um

    def _from_controller(
        self, pos: tuple[int, int] | None
    ) -> tuple[int, int] | None:
        """A controller position pair in the profile's machine space."""
        if pos is None:
            return None
        return (
            self._axis_um_from_controller("x", pos[0]),
            self._axis_um_from_controller("y", pos[1]),
        )

    def _set_known_pos(self, pos: tuple[int, int] | None) -> None:
        """
        Record where the head is, in controller coordinates.

        None means "no longer known", which every consumer treats as a
        reason to read again rather than to invent a zero.
        """
        self._last_known_pos = self._from_controller(pos)

    @staticmethod
    def _axis_limit(
        pos_um: int,
        direction: int,
        axis_range: tuple[int, int],
        margin_um: int,
    ) -> int:
        """The far end of the travel an axis has left, or where it is."""
        low, high = axis_range
        if direction > 0:
            return max(pos_um, high - margin_um)
        if direction < 0:
            return min(pos_um, low + margin_um)
        return pos_um

    async def set_jog_speed(self, speed: int) -> None:
        """
        Remember the press-and-hold jog speed.

        Args:
            speed: Jog speed in mm/min.
        """
        self._jog_speed_mm_min = max(1, int(speed))

    async def jog(self, speed: int, **deltas: float) -> None:
        """
        Move one step of the step-size control and wait for it to land.

        Ignored while another jog or a start-corner move is in flight,
        so clicks cannot queue up behind a hold or behind each other.
        """
        assert self._client
        if self._jog_busy or self._job_running:
            return

        dx_um = 0
        dy_um = 0
        for axis_name, delta in deltas.items():
            axis_lower = axis_name.lower()
            delta_um = int(delta * 1000)
            if axis_lower == "x":
                dx_um += delta_um
            elif axis_lower == "y":
                dy_um += delta_um
        if not (dx_um or dy_um):
            return

        epoch = self._frame_epoch
        with self._head_taken():
            origin = await self._jog_origin()
            if origin is None:
                logger.warning(
                    "Jog not sent: the head position is unknown",
                    extra=self._log_extra("USER_COMMAND"),
                )
                return
            await self._set_travel_speed(speed)
            target = await self._jog_move_to(
                origin[0] + dx_um, origin[1] + dy_um, epoch
            )
            await self._wait_for_jog_settled(origin, target, speed, epoch)

    async def _jog_origin(self) -> tuple[int, int] | None:
        """
        The position a jog is measured from, read back if unknown.

        None when it cannot be established. Every D9 10 this driver
        sends is an absolute target, so an origin that was guessed is
        a full-bed traverse waiting to happen: callers must refuse to
        move rather than substitute a zero.
        """
        assert self._client
        if self._last_known_pos is None:
            self._set_known_pos(await self._client.read_position())
        return self._last_known_pos

    async def _jog_move_to(
        self, x_um: int, y_um: int, epoch: int
    ) -> tuple[int, int]:
        """
        Move the head to an absolute target with the interactive D9 10
        command, clamped to the axis travel. No speed is sent; the
        caller streams it first.

        Nothing is sent once a stop has ended epoch, the frame epoch
        the caller's motion started under: the caller has waited on
        the wire since, for a position or its speed, and a Stop
        pressed meanwhile must be the last word.

        Coordinates in and out are machine space as the profile
        defines it, which a reversed axis makes negative; the
        conversion to the controller's own count happens here.

        D9 10 is the only motion form used. D9 00/01 are decoded as
        relative by ruida_server and by the reference client app, so
        an earlier attempt to use them as absolute targets drove the
        head to the wrong end of the axis.
        """
        assert self._client
        x_lo, x_hi = self._axis_range("x")
        y_lo, y_hi = self._axis_range("y")
        x_um = max(x_lo, min(x_um, x_hi))
        y_um = max(y_lo, min(y_um, y_hi))
        if self._frame_epoch != epoch:
            return x_um, y_um
        await self._client.rapid_move_xy(*self._to_controller(x_um, y_um))
        # Track the commanded target so back-to-back jogs do not
        # compute from a stale polled position.
        self._last_known_pos = (x_um, y_um)
        return x_um, y_um

    async def _wait_for_jog_settled(
        self,
        start: tuple[int, int],
        target: tuple[int, int],
        speed_mm_min: int,
        epoch: int,
    ) -> None:
        """
        Poll until the head reaches a single-step target, or time out.

        A stop ends the wait at once: the head is not going there any
        more.

        The timeout is the move's own travel time plus a grace period,
        so a slow jog over a long step is not cut short. The start has
        to be passed in: _jog_move_to has already overwritten the
        cached position with the commanded target by the time this
        runs.
        """
        assert self._client
        distance_um = max(abs(target[0] - start[0]), abs(target[1] - start[1]))
        speed_um_s = max(1.0, speed_mm_min * 1000.0 / 60.0)
        timeout = distance_um / speed_um_s + self.JOG_SETTLE_GRACE
        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            if self._frame_epoch != epoch:
                return
            pos = self._from_controller(await self._client.read_position())
            if pos is not None:
                self._last_known_pos = pos
                if (
                    abs(pos[0] - target[0]) <= self.JOG_SETTLE_TOLERANCE_UM
                    and abs(pos[1] - target[1]) <= self.JOG_SETTLE_TOLERANCE_UM
                ):
                    return
            await asyncio.sleep(self.JOG_SETTLE_POLL_INTERVAL)

    async def set_wcs_offset(
        self, wcs_slot: str, x: float, y: float, z: float
    ) -> None:
        """
        Set a reference point offset on the controller.

        Args:
            wcs_slot: "REF0" or "REF1"
            x, y, z: Offset in mm (z ignored, Ruida is 2D)
        """
        if wcs_slot == "MACHINE":
            return

        if not self._client:
            return

        if wcs_slot not in self._client.ref_points:
            logger.warning(f"Unknown WCS slot: {wcs_slot}")
            return

        x_um = int(x * 1000)
        y_um = int(y * 1000)

        await self._client.set_ref_point_offset(wcs_slot, x_um, y_um)
        self.wcs_updated.send(self, offsets={wcs_slot: (x, y, z)})

    async def read_wcs_offsets(self) -> dict[str, Pos]:
        """
        Read reference point offsets from the controller.

        Returns offsets for REF0 and REF1 in mm. MACHINE is always zero.
        """
        offsets: dict[str, Pos] = {"MACHINE": (0.0, 0.0, 0.0)}

        if not self._client or not self._is_connected:
            self.wcs_updated.send(self, offsets=offsets)
            return offsets

        for ref_point in self._client.ref_points:
            if ref_point == "MACHINE":
                continue
            result = await self._client.get_ref_point_offset(ref_point)
            if result is not None:
                x_um, y_um = result
                offsets[ref_point] = (x_um / 1000.0, y_um / 1000.0, 0.0)

        self.wcs_updated.send(self, offsets=offsets)
        return offsets

    async def read_parser_state(self) -> str | None:
        if not self._client or not self._is_connected:
            return None
        return await self._client.get_ref_point_mode()

    async def select_wcs(self, wcs: str) -> None:
        """
        Select a reference point mode on the controller.

        Args:
            wcs: "REF0", "REF1", or "MACHINE"
        """
        if not self._client:
            return
        await self._client.select_ref_point(wcs)

    async def run_probe_cycle(
        self, axis: Axis, max_travel: float, feed_rate: int
    ) -> Pos | None:
        self.probe_status_changed.send(self, message="Probe not supported")
        return None

    async def _fetch_card_info(self) -> None:
        if not self._client:
            return
        try:
            card_info = await self._client.get_card_info()
            if card_info:
                card_id, model_name = card_info
                self._card_id = card_id
                device = (
                    f"{model_name or 'Ruida controller'} "
                    f"(Card ID: 0x{card_id:08X})"
                )
            else:
                device = "Ruida controller"
            logger.info(
                f"Identified: {device}",
                extra=self._log_extra("MACHINE_EVENT"),
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - background task boundary
            logger.exception("Could not fetch card info")

    def _on_state_changed(self, sender) -> None:
        self._response_received.set()

    def _on_position_updated(self, sender, axis: str, value_um: int) -> None:
        """
        Handle position update from client.

        The two axes arrive in separate replies, so the cache is only
        published once both are known. Filling the missing one with a
        zero used to hand the next jog a fabricated origin.
        """
        machine_um = self._axis_um_from_controller(axis, value_um)
        pos_mm = machine_um / 1000.0
        current_pos = self.state.machine_pos

        if axis == "x":
            new_pos = (pos_mm, current_pos[1], current_pos[2])
            self._last_x_um = machine_um
        elif axis == "y":
            new_pos = (current_pos[0], pos_mm, current_pos[2])
            self._last_y_um = machine_um
        elif axis == "z":
            new_pos = (current_pos[0], current_pos[1], pos_mm)
        else:
            return

        if new_pos != current_pos:
            self.state = replace(self.state, machine_pos=new_pos)
            logger.debug(
                f"Position update: {axis}={pos_mm:.3f}mm, "
                f"machine_pos={self.state.machine_pos}"
            )
            self.state_changed.send(self, state=self.state)

    def _on_status_changed(
        self, sender, status: TransportStatus, message: str = ""
    ) -> None:
        self._update_connection_status(status, message)

    def _update_connection_status(
        self, status: TransportStatus, message: str = ""
    ) -> None:
        self.connection_status_changed.send(
            self, status=status, message=message
        )

    @property
    def is_connected(self) -> bool:
        return self._is_connected
