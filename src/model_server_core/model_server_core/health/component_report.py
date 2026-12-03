# ====== Code Summary ======
# ComponentReport: derives the GET /health state of each part of the hosted model from what the
# service says is built and from the phase of the background build. The service only knows "built or
# not"; the build's phase tells which unbuilt part is being worked on (the first one, as the parts are
# listed in build order), which ones wait, and which one the build stopped on when it failed.

# ====== Standard Library Imports ======
from __future__ import annotations

from collections.abc import Sequence

# ====== Internal Project Imports ======
from model_server_core.loading import LoadState
from model_server_core.service import ModelComponent

# ====== Local Project Imports ======
from .health_models import ComponentHealth, ComponentState


class ComponentReport:
    """Maps the parts of a service and the build's phase to their GET /health states."""

    def states(
        self, components: Sequence[ModelComponent], load_state: LoadState
    ) -> list[ComponentHealth]:
        """The state of each part, in build order.

        Args:
            components (Sequence[ModelComponent]): The parts, in the order the build loads them.
            load_state (LoadState): The phase of the background build.

        Returns:
            list[ComponentHealth]: One entry per part.
        """
        # The part the build is on: the first eager part not built yet (only while it is building or
        # once it stopped on it).
        current = next((c for c in components if not c.loaded and not c.lazy), None)
        active_state = {
            LoadState.LOADING: ComponentState.LOADING,
            LoadState.FAILED: ComponentState.FAILED,
        }.get(load_state)
        return [
            ComponentHealth(name=c.name, state=self._state_of(c, c is current, active_state).value)
            for c in components
        ]

    @staticmethod
    def _state_of(
        component: ModelComponent, is_current: bool, active_state: ComponentState | None
    ) -> ComponentState:
        """The state of one part."""
        if component.loaded:
            return ComponentState.READY
        if component.lazy:
            return ComponentState.LAZY
        if is_current and active_state is not None:
            return active_state
        return ComponentState.PENDING
