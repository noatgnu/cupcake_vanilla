from dataclasses import dataclass, field
from typing import Callable, Optional

from django.apps import apps


@dataclass(frozen=True)
class ResourceType:
    model_label: str
    access: Callable
    deletion_visible: Optional[Callable] = None
    public: bool = False

    @property
    def model(self):
        return apps.get_model(self.model_label)


@dataclass
class ResourceTypeRegistry:
    _types: dict = field(default_factory=dict)

    def register(self, name, model_label, access, deletion_visible=None, public=False):
        resource_type = ResourceType(model_label, access, deletion_visible, public)
        if self._types.get(name, resource_type) != resource_type:
            raise ValueError(f"resource type {name!r} is already registered for {self._types[name].model_label}")
        self._types[name] = resource_type

    def get(self, name):
        return self._types.get(name)

    def names(self):
        return sorted(self._types)


resource_types = ResourceTypeRegistry()


def _annotation_access(annotation, user):
    return annotation.can_view(user), annotation.can_edit(user)


resource_types.register("annotation", "ccc.Annotation", _annotation_access)
