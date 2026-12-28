"""Plugins: extra tools for the agents, behind one broker.

Two plugins are built in:
- files: the approved-folder tools (list, read, search, drafts, code edits). Switching it
  off takes every file tool away from the agents.
- web: web_search and fetch_url, a small MCP server shipped with the app (plugin_web.py). When a
  search may go ahead without asking is decided in lookup.py.

The person can add any MCP server (a command the app starts). Every plugin:
- declares what it touches (network, files, keys), shown in the Skills & plugins window;
- starts switched off when added, and only runs when the person switches it on;
- asks before each use, unless the person chose "Allow without asking" for it.
Plugin output reaches the model as labelled untrusted data and is logged (tool, timing,
outcome; never the content).
"""

from __future__ import annotations

import json
import re
import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from .fileio import atomic_write_json
from .lookup import KEY_FILE
from .mcp import McpClient, McpError, result_text

PERMISSIONS = ("network", "files", "keys")
TOOL_PREFIX = "p_"


class PluginError(ValueError):
    pass


@dataclass
class Plugin:
    id: str
    name: str
    description: str
    command: list[str]
    permissions: list[str]
    enabled: bool
    ask: bool = True  # ask the person before each use
    builtin: bool = False
    env: dict[str, str] = field(default_factory=dict)


def builtin_plugins(home: Path) -> list[Plugin]:
    return [
        Plugin(id="files", name="Files", description="Read, search and (in draft or code folders) write files in the folders you approved.",
               command=[], permissions=["files"], enabled=True, ask=False, builtin=True),
        Plugin(id="web", name="Web", description="Search the internet (web_search), read public web pages as text (fetch_url) and see old copies of them at the Internet Archive (old_page). Never reaches this computer or your local network. Settings > Looking things up lets searches go ahead without asking.",
               command=[sys.executable, "-m", "axiom_ai_engine.plugin_web"], permissions=["network"], enabled=True, ask=True, builtin=True,
               env={"WEB_SEARCH_KEY_FILE": str(home / KEY_FILE)}),  # where the key is, never the key
    ]


def tool_name(plugin_id: str, tool: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", tool)
    return f"{TOOL_PREFIX}{plugin_id}__{safe}"[:64]


def _summary(arguments: dict[str, Any], limit: int = 300) -> str:
    text = json.dumps(arguments, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class PluginRequest:
    """Shape the run's approval flow expects (same fields as a command request)."""

    folder_id: str
    folder_label: str
    cwd: str
    command: str
    timeout: int
    key: tuple[str, str, str]
    kind: str = "plugin"
    warnings: tuple[str, ...] = ()


class PluginBroker:
    def __init__(self, home: Path) -> None:
        self.path = home / "plugins.json"
        self.home = home
        self._lock = threading.Lock()
        self._clients: dict[str, McpClient] = {}
        self._tools: dict[str, list[dict[str, Any]]] = {}

    # ---- registry ------------------------------------------------------------------
    def _saved(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    def list(self) -> list[Plugin]:
        saved = self._saved()
        overrides = saved.get("builtin") or {}
        plugins = []
        for plugin in builtin_plugins(self.home):
            choice = overrides.get(plugin.id) or {}
            plugin.enabled = bool(choice.get("enabled", plugin.enabled))
            plugin.ask = bool(choice.get("ask", plugin.ask)) if plugin.id != "files" else False
            plugins.append(plugin)
        for item in saved.get("added") or []:
            try:
                plugins.append(Plugin(**{**item, "builtin": False}))
            except TypeError:
                continue
        return plugins

    def get(self, plugin_id: str) -> Plugin:
        for plugin in self.list():
            if plugin.id == plugin_id:
                return plugin
        raise PluginError("There is no such plugin.")

    def enabled(self, plugin_id: str) -> bool:
        try:
            return self.get(plugin_id).enabled
        except PluginError:
            return False

    def add(self, name: str, command: str, args: list[str] | None = None, permissions: list[str] | None = None, description: str = "") -> Plugin:
        name = " ".join(str(name or "").split())[:60]
        command = str(command or "").strip().strip('"')
        if not name or not command:
            raise PluginError("Give the plugin a name and the command that starts it.")
        parts = [command] + [str(arg) for arg in (args or [])][:40]
        perms = [item for item in (permissions or []) if item in PERMISSIONS]
        plugin = Plugin(id=f"x{uuid4().hex[:6]}", name=name, description=str(description or "")[:300], command=parts,
                        permissions=perms, enabled=False, ask=True)
        with self._lock:
            saved = self._saved()
            saved.setdefault("added", []).append({key: value for key, value in asdict(plugin).items() if key != "builtin"})
            atomic_write_json(self.path, saved)
        return plugin

    def update(self, plugin_id: str, *, enabled: bool | None = None, ask: bool | None = None) -> Plugin:
        plugin = self.get(plugin_id)
        with self._lock:
            saved = self._saved()
            if plugin.builtin:
                choice = saved.setdefault("builtin", {}).setdefault(plugin_id, {})
                if enabled is not None:
                    choice["enabled"] = bool(enabled)
                if ask is not None and plugin_id != "files":
                    choice["ask"] = bool(ask)
            else:
                for item in saved.get("added") or []:
                    if item.get("id") == plugin_id:
                        if enabled is not None:
                            item["enabled"] = bool(enabled)
                        if ask is not None:
                            item["ask"] = bool(ask)
            atomic_write_json(self.path, saved)
        if enabled is False:
            self._stop(plugin_id)
        return self.get(plugin_id)

    def remove(self, plugin_id: str) -> bool:
        plugin = self.get(plugin_id)
        if plugin.builtin:
            raise PluginError("Built-in plugins can be switched off but not removed.")
        self._stop(plugin_id)
        with self._lock:
            saved = self._saved()
            saved["added"] = [item for item in saved.get("added") or [] if item.get("id") != plugin_id]
            atomic_write_json(self.path, saved)
        return True

    # ---- running -------------------------------------------------------------------
    def _client(self, plugin: Plugin) -> McpClient:
        with self._lock:
            client = self._clients.get(plugin.id)
            if client is None or not client.alive():
                client = McpClient(plugin.command, env=plugin.env or None, cwd=str(self.home))
                self._clients[plugin.id] = client
                self._tools.pop(plugin.id, None)
        if not client.alive():
            client.start()
        return client

    def _stop(self, plugin_id: str) -> None:
        with self._lock:
            client = self._clients.pop(plugin_id, None)
            self._tools.pop(plugin_id, None)
        if client is not None:
            client.stop()

    def stop_all(self) -> None:
        for plugin_id in list(self._clients):
            self._stop(plugin_id)

    def tools(self, plugin: Plugin) -> list[dict[str, Any]]:
        if plugin.id not in self._tools:
            self._tools[plugin.id] = self._client(plugin).list_tools()[:40]
        return self._tools[plugin.id]

    def tool_specs(self) -> tuple[list[dict[str, Any]], list[str]]:
        """OpenAI-style tool specs for every switched-on MCP plugin, plus any start-up problems."""
        specs: list[dict[str, Any]] = []
        problems: list[str] = []
        for plugin in self.list():
            if plugin.builtin and plugin.id == "files" or not plugin.enabled:
                continue
            try:
                for tool in self.tools(plugin):
                    schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {"type": "object", "properties": {}}
                    specs.append({"type": "function", "function": {
                        "name": tool_name(plugin.id, str(tool["name"])),
                        "description": f"[{plugin.name} plugin] {str(tool.get('description') or '')[:600]}",
                        "parameters": schema,
                    }})
            except McpError as error:
                problems.append(f"{plugin.name}: {error}")
        return specs, problems

    def resolve(self, name: str) -> tuple[Plugin, str]:
        if not name.startswith(TOOL_PREFIX) or "__" not in name:
            raise PluginError("Not a plugin tool.")
        plugin_id, _sep, _rest = name[len(TOOL_PREFIX):].partition("__")
        plugin = self.get(plugin_id)
        if not plugin.enabled or plugin.id == "files":
            raise PluginError(f"The {plugin.name} plugin is switched off.")
        for tool in self.tools(plugin):
            if tool_name(plugin.id, str(tool["name"])) == name:
                return plugin, str(tool["name"])
        raise PluginError("That plugin has no such tool.")

    def request_for(self, plugin: Plugin, tool: str, arguments: dict[str, Any]) -> PluginRequest:
        return PluginRequest(folder_id=plugin.id, folder_label=plugin.name, cwd=".", command=f"{tool} {_summary(arguments)}",
                             timeout=120, key=(plugin.id, tool, "*"))

    def call(self, plugin: Plugin, tool: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        try:
            result = self._client(plugin).call_tool(tool, arguments)
        except McpError:
            self._stop(plugin.id)  # a broken plugin starts fresh next time
            raise
        return result_text(result)
