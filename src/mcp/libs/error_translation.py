# ====== Code Summary ======
# The single choke point that keeps every tool's error informative: a raw `docforge_sdk`
# `APIStatusError` reaching the LLM as-is carries only "API request failed with status 404" — the
# useful REST error body (e.g. "collection name already exists") never reaches the model, so it
# can't self-correct. Likewise, a bare pydantic `ValidationError` raised while a tool builds a typed
# SDK model from the LLM's plain-dict arguments (e.g. `FieldSpec(**field)`) would otherwise fall
# through to MCPServer's generic unhandled-exception path and lose its per-field detail.
# `ErrorTranslatingMCPServer` wraps every tool at registration time (the ONE place `@mcp.tool()`
# funnels through — `MCPServer.add_tool`) so no individual tool file needs its own try/except. What
# the message may carry (the API's public detail only, bounded) is ToolErrorMessages' job.

from __future__ import annotations

# ====== Standard Library Imports ======
import functools
from collections.abc import Awaitable, Callable
from typing import Any

# ====== Third-Party Library Imports ======
from docforge_sdk import APIConnectionError, APIStatusError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import Icon, ToolAnnotations
from pydantic import ValidationError

# ====== Local Project Imports ======
from .compact_json import compact_result
from .tool_error_messages import ToolErrorMessages

AnyAsyncTool = Callable[..., Awaitable[Any]]

# The one renderer of the messages a failed tool call raises (stateless; logs the raw detail).
_MESSAGES = ToolErrorMessages()


def translate_sdk_errors(fn: AnyAsyncTool) -> AnyAsyncTool:
    """
    Wrap an async tool function so a failed SDK call surfaces the API's public error to the LLM.

    Args:
        fn (AnyAsyncTool): The tool function to wrap.

    Returns:
        AnyAsyncTool: The wrapped function. `functools.wraps` keeps `__wrapped__` pointed at `fn`,
            so MCPServer's signature introspection (which follows it) still builds the correct
            argument model.
    """

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except APIStatusError as exc:
            raise ToolError(_MESSAGES.status_error(exc)) from exc
        except APIConnectionError as exc:
            raise ToolError(_MESSAGES.connection_error(exc)) from exc
        except ValidationError as exc:
            raise ToolError(_MESSAGES.validation_error(exc)) from exc

    return wrapper


class ErrorTranslatingMCPServer(MCPServer):
    """A `MCPServer` whose every registered tool has SDK API errors translated before they reach MCPServer's own generic exception handling."""

    def add_tool(
        self,
        fn: AnyAsyncTool,
        name: str | None = None,
        title: str | None = None,
        description: str | None = None,
        annotations: ToolAnnotations | None = None,
        icons: list[Icon] | None = None,
        meta: dict[str, Any] | None = None,
        structured_output: bool | None = None,
    ) -> None:
        """Register `fn` wrapped by `translate_sdk_errors` — see `MCPServer.add_tool` for the args."""
        # 1. Register normally (the wrappers keep the original signature for introspection);
        #    compact_result makes every structured return NON-indented JSON text (token cost)
        super().add_tool(
            translate_sdk_errors(compact_result(fn)),
            name=name,
            title=title,
            description=description,
            annotations=annotations,
            icons=icons,
            meta=meta,
            structured_output=structured_output,
        )
        # 2. Reject unknown arguments: MCPServer's ArgModelBase silently drops extras, so a wrong
        #    argument name (e.g. `page=5` where no `page` exists) would "succeed" unnoticed.
        self._forbid_extra_arguments(name or fn.__name__)

    def _forbid_extra_arguments(self, tool_name: str) -> None:
        """
        Make a registered tool's argument model reject unknown arguments.

        Args:
            tool_name (str): The registered tool's name.
        """
        tool = self._tool_manager.get_tool(tool_name)
        if tool is None:
            return
        arg_model = tool.fn_metadata.arg_model
        arg_model.model_config["extra"] = "forbid"
        arg_model.model_rebuild(force=True)
        # The advertised JSON schema must reflect it (additionalProperties: false).
        tool.parameters = arg_model.model_json_schema(by_alias=True)


__all__ = ["ErrorTranslatingMCPServer", "translate_sdk_errors"]
