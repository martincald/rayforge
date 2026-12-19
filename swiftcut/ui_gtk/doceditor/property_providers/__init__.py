from .base import PropertyProvider, property_provider_registry
from .layer import LayerPropertyProvider
from .transform import TransformPropertyProvider
from .workpiece import TabsPropertyProvider, WorkpieceInfoProvider


def register_builtin_providers():
    """Register all built-in property providers."""
    property_provider_registry.register(LayerPropertyProvider, "")
    property_provider_registry.register(TransformPropertyProvider, "")
    property_provider_registry.register(WorkpieceInfoProvider, "")
    property_provider_registry.register(TabsPropertyProvider, "")


__all__ = [
    "LayerPropertyProvider",
    "PropertyProvider",
    "TabsPropertyProvider",
    "TransformPropertyProvider",
    "WorkpieceInfoProvider",
    "property_provider_registry",
    "register_builtin_providers",
]
