"""Secret reference 端口与进程内 adapter; 明文只在最终执行边界短暂出现。"""

from __future__ import annotations

from typing import Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr

from my_agent.tools.network import domain_is_allowed


class SecretDefinition(BaseModel):
    """把一个 secret 限定到明确工具和可选网络域名。"""

    name: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")
    value: SecretStr
    allowed_tools: list[str] = Field(min_length=1)
    allowed_domains: list[str] = Field(default_factory=list[str])


class SecretResolver(Protocol):
    def resolve(
        self,
        reference: str,
        *,
        tool_name: str,
        target_url: str | None = None,
    ) -> str: ...


class DenyAllSecretResolver:
    def resolve(
        self,
        reference: str,
        *,
        tool_name: str,
        target_url: str | None = None,
    ) -> str:
        del reference, tool_name, target_url
        raise PermissionError("No secret references are configured.")


class InMemorySecretResolver:
    """按名称查找 SecretStr, 并在返回明文前检查能力范围。"""

    def __init__(self, definitions: list[SecretDefinition]) -> None:
        self._definitions = {item.name: item for item in definitions}
        if len(self._definitions) != len(definitions):
            raise ValueError("Secret definition names must be unique.")

    def resolve(
        self,
        reference: str,
        *,
        tool_name: str,
        target_url: str | None = None,
    ) -> str:
        prefix = "secret://"
        if not reference.startswith(prefix) or len(reference) == len(prefix):
            raise ValueError("Secret values must be provided as secret:// references.")
        name = reference[len(prefix) :]
        definition = self._definitions.get(name)
        if definition is None:
            raise KeyError(f"Secret reference {name!r} is not configured.")
        if tool_name not in definition.allowed_tools:
            raise PermissionError(f"Secret reference {name!r} is not allowed for this tool.")
        if definition.allowed_domains:
            if target_url is None:
                raise PermissionError(f"Secret reference {name!r} requires a network target.")
            host = urlsplit(target_url).hostname or ""
            if not domain_is_allowed(host, tuple(definition.allowed_domains)):
                raise PermissionError(
                    f"Secret reference {name!r} is not allowed for target domain {host!r}."
                )
        return definition.value.get_secret_value()
