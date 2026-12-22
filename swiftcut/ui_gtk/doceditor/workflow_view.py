import logging
from gettext import gettext as _
from typing import TYPE_CHECKING, cast

from gi.repository import Gtk

from ...core.step_registry import step_registry
from ...core.undo.list_cmd import ListItemCommand, ReorderListCommand
from ...core.workflow import Workflow
from ..layout import ROW_MIN_HEIGHT_COMPACT, SPACE_CONTROL
from ..shared.draglist import DragListBox
from ..shared.expander import ExpanderWithButton
from ..shared.gtk import release_tree
from ..shared.popover_menu import PopoverMenu
from .step_box import StepBox
from .step_settings.dialog import StepSettingsDialog

if TYPE_CHECKING:
    from ...core.layer import Layer
    from ...doceditor.editor import DocEditor

logger = logging.getLogger(__name__)


class WorkflowView(ExpanderWithButton):
    """
    A widget that displays a collapsible, reorderable list of Steps
    for a given Workflow.
    """

    def __init__(
        self,
        editor: "DocEditor",
        workflow: Workflow,
        **kwargs,
    ):
        super().__init__(button_label=_("Add New Step..."), **kwargs)
        self.workflow: Workflow | None = None
        self.editor = editor
        self.set_expanded(True)

        self.draglist = DragListBox()
        self.draglist.reordered.connect(self.on_workflow_reordered)
        self.empty_label = Gtk.Label(label=_("No steps yet. Add one with +"))
        self.empty_label.add_css_class("dim-label")
        self.empty_label.set_margin_top(SPACE_CONTROL)
        self.empty_label.set_margin_bottom(SPACE_CONTROL)
        # Past its cap the list scrolls inside the card, under a header
        # that stays put.
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
        )
        self.scroller.set_propagate_natural_height(True)
        self.scroller.set_propagate_natural_width(True)
        self.scroller.add_css_class("sc-more")
        self.scroller.set_child(self.draglist)
        self.append_content(self.scroller)
        self.append_content(self.empty_label)

        self.add_button.connect("clicked", self.on_button_add_clicked)

        self.set_workflow(workflow)

    def set_max_height(self, cap: int):
        """Hold the card, header included, to cap pixels tall."""
        header = self.header.get_height() or ROW_MIN_HEIGHT_COMPACT
        self.scroller.set_max_content_height(
            max(ROW_MIN_HEIGHT_COMPACT, cap - header)
        )

    def set_workflow(self, workflow: Workflow | None):
        """Sets the view to display a different workflow."""
        if self.workflow:
            try:
                # Disconnect old handlers
                self.workflow.updated.disconnect(self.on_workflow_changed)
                self.workflow.descendant_added.disconnect(
                    self.on_workflow_changed
                )
                self.workflow.descendant_removed.disconnect(
                    self.on_workflow_changed
                )
            except (TypeError, ValueError):
                pass

        self.workflow = workflow
        self.set_visible(bool(self.workflow))

        if self.workflow:
            # Connect to signals that indicate a change in the workflow's
            # properties or its list of children.
            self.workflow.updated.connect(self.on_workflow_changed)
            self.workflow.descendant_added.connect(self.on_workflow_changed)
            self.workflow.descendant_removed.connect(self.on_workflow_changed)
            # Trigger initial full population and metadata update
            self.on_workflow_changed(self.workflow)

    def on_workflow_changed(self, sender, **kwargs):
        """
        Handles any change to the workflow (structural or property) by
        updating the UI completely.
        """
        if not self.workflow:
            return

        # Update metadata
        count = len(self.workflow.steps)
        self.set_title(self.workflow.name)
        self.set_subtitle(
            _("{count} step").format(count=count)
            if count == 1
            else _("{count} steps").format(count=count)
        )

        self.empty_label.set_visible(count == 0)
        self.scroller.set_visible(count > 0)

        # Rebuild the list of step widgets
        self.update_list()

    def update_list(self):
        """
        Re-populates the draglist to match the state of the workflow's steps.
        """
        if not self.workflow or not self.workflow.doc:
            return

        # Check if the list of steps is already in sync to avoid unnecessary
        # rebuilds.
        current_steps = [row.data for row in self.draglist]  # type: ignore
        if current_steps == self.workflow.steps:
            # The list structure is the same, just tell each stepbox to
            # update its summary.
            for i, row in enumerate(self.draglist):
                row = cast(Gtk.ListBoxRow, row)
                stepbox = row.stepbox  # type: ignore
                stepbox.set_step_number(i + 1)
                stepbox.on_step_changed(stepbox.step)
            return

        # If the list structure has changed, rebuild it completely.
        old_rows = list(self.draglist)
        self.draglist.remove_all()
        # A step box's handlers are its own methods (a cycle
        # through C): the old rows and their document lived on.
        for old_row in old_rows:
            release_tree(old_row)
        for seq, step in enumerate(self.workflow, start=1):
            row = Gtk.ListBoxRow()
            row.data = step  # type: ignore # Store model for reordering
            stepbox = StepBox(
                self.editor,
                step,
                step_number=seq,
            )
            stepbox.delete_clicked.connect(self.on_button_delete_clicked)
            row.stepbox = stepbox  # type: ignore
            row.set_child(stepbox)
            self.draglist.add_row(row)

    def on_button_add_clicked(self, button):
        """Shows a popup to select and add a new step type."""
        if not self.workflow or not self.workflow.doc:
            return

        machine = self.editor.context.machine
        popup = PopoverMenu(
            step_factories=step_registry.get_factories(
                machine.get_capabilities() if machine else None
            ),
            context=self.editor.context,
        )
        popup.set_parent(button)
        popup.popup()
        popup.connect("closed", self.on_add_dialog_response)

    def on_add_dialog_response(self, popup: PopoverMenu):
        """Handles the creation of a new step after the popup closes."""
        if not self.workflow or not self.workflow.doc:
            return
        if popup.selected_item:
            step_factory = popup.selected_item
            new_step = step_factory(self.editor.context)
            name = _("Add step '{name}'").format(name=new_step.name)

            # One undo entry for the step and its layer's recipe color.
            with self.workflow.doc.history_manager.transaction(name):
                # Apply best recipe using helper method
                self.editor.step.apply_best_recipe_to_step(
                    new_step, layer=cast("Layer", self.workflow.parent)
                )

                command = ListItemCommand(
                    owner_obj=self.workflow,
                    item=new_step,
                    undo_command="remove_step",
                    redo_command="add_step",
                    name=name,
                )
                self.workflow.doc.history_manager.execute(command)

            # Open the step settings dialog for the new step
            StepSettingsDialog.present_for_step(
                self.editor, new_step, self.get_root()
            )

    def on_button_delete_clicked(self, sender, step, **kwargs):
        """Handles deletion of a step with an undoable command."""
        if not self.workflow or not self.workflow.doc:
            return
        new_list = [s for s in self.workflow.steps if s is not step]
        command = ReorderListCommand(
            target_obj=self.workflow,
            list_property_name="steps",
            new_list=new_list,
            setter_method_name="set_steps",
            name=_("Remove step '{name}'").format(name=step.name),
        )
        self.workflow.doc.history_manager.execute(command)

    def on_workflow_reordered(self, sender, **kwargs):
        """Handles reordering of steps with an undoable command."""
        if not self.workflow or not self.workflow.doc:
            return
        new_order = [row.data for row in self.draglist]  # type: ignore
        command = ReorderListCommand(
            target_obj=self.workflow,
            list_property_name="steps",
            new_list=new_order,
            setter_method_name="set_steps",
            name=_("Reorder steps"),
        )
        self.workflow.doc.history_manager.execute(command)
