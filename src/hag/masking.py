"""Masking secrets before they reach a submitted document.

Identifying material is sent to a registration body and may be shown to
reviewers. A hard-coded API key or a colleague's phone number does not belong
in it, and the risk is not hypothetical: source trees routinely contain test
credentials that nobody cleaned up.

The masks keep the shape of the value, so the code still reads as code and a
reviewer can see a secret was there. Removing the line entirely would create a
gap in the program; replacing the whole value with stars would misrepresent the
literal's type.

What is masked:
  * values assigned to keys that name a credential, quoted or not
  * well-known token prefixes (sk-, ghp_, AKIA, ...)
  * private IP addresses
  * mainland mobile numbers
  * email addresses

Detecting is always on. Masking changes the text, so it is reported for every
match: the summary states how many values were replaced, and the caller decides
whether that is acceptable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MaskRule:
    name: str
    pattern: re.Pattern[str]
    replacement: str

    def apply(self, line: str) -> tuple[str, int]:
        """Return the masked line and how many replacements were made."""
        return self.pattern.subn(self.replacement, line)


# Each rule keeps enough of the value to show that something was removed while
# making it unusable.
_NON_SECRET_VALUES = frozenset(
    {
        "true",
        "false",
        "null",
        "none",
        "nil",
        "undefined",
        "nan",
        "required",
        "optional",
        "invalid",
        "valid",
        "empty",
        "string",
        "number",
        "boolean",
        "object",
        "array",
        "unknown",
        "error",
        "success",
        "ok",
        "missing",
        "default",
        "placeholder",
        "todo",
        "type",
        "value",
        "text",
        "enabled",
        "disabled",
        "yes",
        "no",
        "on",
        "off",
        "bearer",
        "basic",
        "必填",
        "可选",
        "无效",
        "有效",
        "空",
        "字符串",
        "数字",
        "布尔",
        "未知",
    }
)

_NUMERIC_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|0[xX][0-9a-fA-F]+)$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DOTTED_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+$")

_PASSWORD_WORDS = frozenset({"password", "passwd", "pwd", "pass", "passphrase", "passcode"})
_SECRET_WORDS = frozenset({"secret", "credential", "credentials"})
_TOKEN_WORDS = frozenset({"token"})
_COMBINED_CREDENTIAL_WORDS = frozenset(
    {
        "apikey",
        "apisecret",
        "clientsecret",
        "accesskey",
        "secretkey",
        "privatekey",
        "encryptionkey",
        "signingkey",
        "masterkey",
        "accesstoken",
        "authtoken",
        "refreshtoken",
        "bearertoken",
    }
)
_KEY_QUALIFIERS = frozenset(
    {
        "api",
        "access",
        "secret",
        "private",
        "encryption",
        "signing",
        "master",
        "auth",
        "client",
        "app",
        "session",
        "bearer",
        "refresh",
    }
)
_KEY_REJECT_WORDS = frozenset(
    {
        "max",
        "min",
        "limit",
        "count",
        "size",
        "length",
        "len",
        "ttl",
        "timeout",
        "expiry",
        "expires",
        "total",
        "num",
        "number",
        "is",
        "has",
        "valid",
        "invalid",
        "check",
        "validate",
        "format",
        "parse",
        "tokenize",
        "need",
        "needs",
        "require",
        "required",
    }
)
_CODE_RECEIVERS = frozenset(
    {
        "config",
        "cfg",
        "settings",
        "options",
        "opts",
        "params",
        "args",
        "kwargs",
        "self",
        "this",
        "cls",
        "os",
        "sys",
        "environ",
        "env",
        "process",
        "request",
        "req",
        "res",
        "response",
        "ctx",
        "context",
        "data",
        "payload",
        "body",
        "user",
        "account",
        "db",
        "cache",
        "session",
        "store",
        "vault",
        "secret_store",
        "tokenizer",
        "jwt",
        "header",
        "headers",
        "props",
        "state",
        "app",
        "client",
        "server",
        "form",
        "forms",
        "event",
        "events",
        "target",
        "currenttarget",
        "document",
        "window",
        "location",
        "navigator",
        "history",
        "localstorage",
        "sessionstorage",
        "router",
        "route",
        "controller",
        "service",
        "repository",
        "repo",
        "model",
        "schema",
        "table",
        "collection",
        "array",
        "list",
        "dict",
        "mapping",
        "map",
        "set",
        "record",
        "entry",
        "item",
        "element",
        "node",
        "ref",
        "obj",
        "object",
        "instance",
        "entity",
        "current",
        "active",
        "selected",
        "query",
        "result",
        "output",
        "input",
        "source",
        "destination",
        "parent",
        "child",
        "module",
        "exports",
        "global",
        "globalthis",
        "core",
        "http",
        "https",
        "axios",
        "console",
        "logger",
        "log",
        "orm",
        "cookie",
        "cookies",
        "formdata",
        "controls",
        "field",
        "fields",
        "property",
        "properties",
        "member",
        "members",
    }
)
_REFERENCE_PREFIXES = (
    "get_",
    "read_",
    "load_",
    "fetch_",
    "from_",
    "parse_",
    "resolve_",
    "require_",
    "check_",
    "validate_",
    "find_",
    "lookup_",
    "compute_",
    "calculate_",
    "build_",
    "make_",
    "create_",
    "derive_",
    "extract_",
)
_REFERENCE_SUFFIXES = (
    "_hash",
    "_id",
    "_path",
    "_file",
    "_name",
    "_type",
    "_len",
    "_length",
    "_count",
    "_size",
    "_ref",
    "_fn",
    "_func",
    "_key",
    "_value",
    "_token",
    "_password",
    "_pw",
    "_pwd",
    "_pass",
    "_secret",
    "_data",
    "_result",
    "_status",
    "_method",
)
_STRING_PREFIXES = frozenset({"f", "r", "b", "u", "br", "rb", "fr", "rf", "t"})
_LEADING_ASSIGNMENT_RE = re.compile(
    r"""^[A-Za-z_][A-Za-z0-9_.-]*\s*[:=](?!=)"""
)
_CODE_DECLARATION_RE = re.compile(r"\b(?:const|let|var)\s+$")
_EXPRESSION_HEAD_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$.]*(?=\s*[\(\[])")

_ASSIGNMENT_RE = re.compile(
    r"""(?<![\w.$])(?P<q>["']?)(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)(?P=q)"""
    r"""\s*(?P<sep>[:=])(?!=)\s*"""
)


def _split_key_words(key: str) -> list[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key)
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)
    for separator in "_.-":
        spaced = spaced.replace(separator, " ")
    return [word.lower() for word in spaced.split() if word]


def _is_credential_key(key: str) -> bool:
    words = _split_key_words(key)
    if not words:
        return False
    if words[-1] == "key":
        if len(words) < 2 or words[-2] not in _KEY_QUALIFIERS:
            return False
    elif words[-1] in _COMBINED_CREDENTIAL_WORDS:
        pass
    elif words[-1] == "pass":
        if len(words) < 2:
            return False
    elif not (
        words[-1] in _PASSWORD_WORDS
        or words[-1] in _SECRET_WORDS
        or words[-1] in _TOKEN_WORDS
    ):
        return False
    return not any(word in _KEY_REJECT_WORDS for word in words[:-1])


def _is_plain_token_key(key: str) -> bool:
    return _split_key_words(key) == ["token"]


def _credential_nouns(key: str) -> frozenset[str]:
    words = _split_key_words(key)
    nouns = {
        word
        for word in words
        if word in _PASSWORD_WORDS or word in _SECRET_WORDS or word in _TOKEN_WORDS or word == "key"
    }
    return frozenset(nouns or {words[-1]})


def _is_masked_token(value: str) -> bool:
    trimmed = value.strip()
    return bool(trimmed) and trimmed.strip("*") == ""


def _looks_like_reference_identifier(identifier: str, key: str) -> bool:
    stripped = identifier.lstrip("$")
    if not stripped:
        return False
    if len(stripped) == 1:
        return True
    lowered = stripped.lower()
    tokens = _split_key_words(stripped)
    nouns = _credential_nouns(key)
    if any(token in nouns for token in tokens):
        return True
    if lowered in {
        "password",
        "passwd",
        "pwd",
        "pw",
        "pass",
        "passphrase",
        "passcode",
        "secret",
        "credential",
        "credentials",
        "token",
        "key",
    }:
        return True
    if re.search(r"[a-z][A-Z]", stripped):
        return True
    if lowered in _CODE_RECEIVERS:
        return True
    if lowered.startswith(_REFERENCE_PREFIXES) or lowered.endswith(_REFERENCE_SUFFIXES):
        return True
    return any(token in _CODE_RECEIVERS for token in tokens)


def _looks_like_attribute_chain(value: str, key: str) -> bool:
    if not _DOTTED_IDENTIFIER_RE.fullmatch(value):
        return False
    if not value.startswith("eyJ") and any(
        re.search(r"[a-z][A-Z]", segment) for segment in value.split(".")
    ):
        return True
    key_nouns = _credential_nouns(key)
    for segment in value.split("."):
        lowered = segment.lower()
        tokens = _split_key_words(segment)
        if lowered in _CODE_RECEIVERS or any(token in _CODE_RECEIVERS for token in tokens):
            return True
        if any(token in key_nouns for token in tokens):
            return True
    return False


def _scan_prefix_context(prefix: str) -> tuple[int, bool]:
    depth = 0
    quote: str | None = None
    index = 0
    while index < len(prefix):
        char = prefix[index]
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in {"'", '"', "`"}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")" and depth > 0:
            depth -= 1
        index += 1
    return depth, quote is not None


def _read_quoted_value(line: str, start: int) -> tuple[str, int]:
    quote = line[start]
    index = start + 1
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return line[start : index + 1], index + 1
        index += 1
    return "", start


def _read_unquoted_value(
    line: str, start: int, *, in_quote: bool, is_query: bool
) -> tuple[str, int, bool]:
    index = start
    depth = 0
    code_expression_hint = False
    while index < len(line):
        char = line[index]
        if char.isspace():
            break
        if is_query and char == "&":
            break
        if char in {"'", '"', "`"}:
            if in_quote:
                break
            if depth > 0:
                code_expression_hint = True
            break
        if not in_quote:
            if char in "([{":
                depth += 1
            elif char in ")]}" and depth > 0:
                depth -= 1
        index += 1
    return line[start:index], index, code_expression_hint


def _balanced_expression_head(value: str) -> str | None:
    match = _EXPRESSION_HEAD_RE.match(value)
    if match is None:
        return None
    opener_index = match.end()
    if opener_index >= len(value):
        return None
    opener = value[opener_index]
    if opener not in "([":
        return None
    closer = ")" if opener == "(" else "]"
    depth = 0
    quote: str | None = None
    index = opener_index
    while index < len(value):
        char = value[index]
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in {"'", '"', "`"}:
            quote = char
        elif char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return match.group(0)
        index += 1
    return None


def _looks_like_env_reference(name: str, key: str) -> bool:
    if not _IDENTIFIER_RE.fullmatch(name):
        return False
    if name == name.upper() and any(char.isalpha() for char in name):
        return True
    return _looks_like_reference_identifier(name, key)


def _rest_allows_mask(value: str, rest: str, *, is_query: bool) -> bool:
    if not rest:
        return True
    if is_query and rest.startswith("&"):
        return True
    if rest.startswith(("'", '"', "`")):
        return True
    trimmed = rest.lstrip()
    if not trimmed:
        return True
    if trimmed.startswith(("#", "//", "--")):
        return True
    if _LEADING_ASSIGNMENT_RE.match(trimmed):
        return True
    if value.endswith((";", ",")):
        return True
    return trimmed[0] in ")]}"


def _should_mask_unquoted_value(
    key: str,
    value: str,
    rest: str,
    *,
    code_declaration: bool = False,
    spaced_equals: bool = False,
    is_query: bool = False,
    code_expression_hint: bool = False,
    preserved_suffix: str = "",
) -> bool:
    if code_expression_hint or not value or _is_masked_token(value):
        return False
    core = value
    if preserved_suffix and core.endswith(preserved_suffix):
        core = core[: -len(preserved_suffix)]
    if not core or _is_masked_token(core):
        return False
    if core.lower() in _STRING_PREFIXES and rest.startswith(("'", '"')):
        return False
    if not _rest_allows_mask(core, rest, is_query=is_query):
        return False
    normalized = core.strip(".,;:!?)]}").lower()
    if normalized in _NON_SECRET_VALUES:
        return False
    if core.startswith("$"):
        return not _looks_like_env_reference(core[1:], key)
    if _NUMERIC_RE.fullmatch(normalized):
        return not _is_plain_token_key(key)
    if code_declaration or (spaced_equals and preserved_suffix):
        return False
    if core[0] in "([{":
        return False
    expression_head = _balanced_expression_head(core)
    if expression_head is not None:
        first = expression_head.split(".", 1)[0].lower()
        if (
            spaced_equals
            or "." in expression_head
            or first in _CODE_RECEIVERS
            or expression_head.lower().startswith(_REFERENCE_PREFIXES)
            or _looks_like_reference_identifier(first, key)
        ):
            return False
        return True
    if _DOTTED_IDENTIFIER_RE.fullmatch(core):
        return not _looks_like_attribute_chain(core, key)
    if _IDENTIFIER_RE.fullmatch(core):
        return not _looks_like_reference_identifier(core, key)
    return True


def _mask_credential_assignments(line: str) -> tuple[str, int]:
    pieces: list[str] = []
    cursor = 0
    count = 0
    position = 0
    while True:
        match = _ASSIGNMENT_RE.search(line, position)
        if match is None:
            break
        key = match.group("key")
        if not _is_credential_key(key):
            position = match.start("key") + 1
            continue
        value_start = match.end()
        if value_start >= len(line):
            position = match.start("key") + 1
            continue
        prefix = line[match.start() : value_start]
        preceding = line[match.start() - 1] if match.start() > 0 else ""
        is_query = preceding in {"?", "&"}
        depth, in_quote = _scan_prefix_context(line[: match.start()])
        separator = match.group("sep")
        before_separator = line[match.end("key") : match.start("sep")]
        after_separator = line[match.end("sep") : value_start]
        spaced_equals = separator == "=" and bool(before_separator or after_separator)
        code_declaration = bool(_CODE_DECLARATION_RE.search(line[: match.start("key")]))
        replacement: str | None = None
        end = value_start
        first = line[value_start]
        if first in {'"', "'"}:
            quoted, quote_end = _read_quoted_value(line, value_start)
            if quoted:
                quote = quoted[0]
                inner = quoted[1:-1]
                if inner and not _is_masked_token(inner):
                    replacement = f"{prefix}{quote}****{quote}"
                    end = quote_end
        elif depth == 0 or in_quote:
            value, value_end, code_hint = _read_unquoted_value(
                line, value_start, in_quote=in_quote, is_query=is_query
            )
            rest = line[value_end:]
            preserved_suffix = ""
            if (code_declaration or (spaced_equals and rest == "")) and value.endswith(";"):
                preserved_suffix = ";"
            if value and _should_mask_unquoted_value(
                key,
                value,
                rest,
                code_declaration=code_declaration,
                spaced_equals=spaced_equals,
                is_query=is_query,
                code_expression_hint=code_hint,
                preserved_suffix=preserved_suffix,
            ):
                replacement = f"{prefix}****{preserved_suffix}"
                end = value_end
        if replacement is None:
            position = match.start("key") + 1
            continue
        pieces.append(line[cursor : match.start()])
        pieces.append(replacement)
        cursor = end
        position = end
        count += 1
    if count == 0:
        return line, 0
    pieces.append(line[cursor:])
    return "".join(pieces), count


_MASK_RULES: tuple[MaskRule, ...] = (
    MaskRule(
        "平台密钥",
        # The common prefixes fall into two shapes: `sk-...` and `ghp_...` use
        # a separator, while AWS access key IDs are `AKIA` followed directly by
        # sixteen characters. Both are covered.
        re.compile(
            r"\b(?:(?:sk|pk|ghp|gho|ghs|glpat|xox[baprs])[-_][A-Za-z0-9_-]{8,}"
            r"|(?:AKIA|ASIA)[A-Z0-9]{12,})\b"
        ),
        "****",
    ),
    MaskRule(
        "JWT",
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*(?![A-Za-z0-9_-])"
        ),
        "****",
    ),
    MaskRule(
        "认证头",
        re.compile(
            r"""(?i)\b(Authorization\s*[:=]\s*(?:Bearer|Basic|Token)\s+)([^\s"']+)"""
        ),
        r"\1****",
    ),
    MaskRule(
        "URL凭据",
        re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^\s/@:]*):([^\s/@]+)(@)"),
        r"\1\2:****\4",
    ),
    MaskRule(
        "内网IP",
        re.compile(r"\b(?:10|192\.168|127)(?:\.\d{1,3}){2,3}\b"),
        "***.***.***.***",
    ),
    MaskRule(
        "内网IP",
        re.compile(r"\b172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}\b"),
        "***.***.***.***",
    ),
    MaskRule(
        "手机号",
        re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
        "***********",
    ),
    MaskRule(
        "邮箱",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "***@***",
    ),
)


def mask_line(line: str) -> tuple[str, list[str]]:
    """Mask one line, returning the result and the names of rules that fired."""
    fired: list[str] = []
    text, count = _mask_credential_assignments(line)
    if count:
        fired.append("凭据赋值")
    for rule in _MASK_RULES:
        text, count = rule.apply(text)
        if count:
            fired.append(rule.name)
    return text, fired


@dataclass(slots=True)
class MaskReport:
    total_replacements: int = 0
    rules: dict[str, int] = None  # type: ignore[assignment]
    samples: list[tuple[str, int]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.rules is None:
            self.rules = {}
        if self.samples is None:
            self.samples = []

    def record(self, path: str, line_no: int, names: list[str]) -> None:
        self.total_replacements += 1
        for name in names:
            self.rules[name] = self.rules.get(name, 0) + 1
        if len(self.samples) < 10:
            self.samples.append((path, line_no))

    @property
    def fired(self) -> bool:
        return self.total_replacements > 0

    def summary(self) -> str:
        if not self.fired:
            return "未发现需要脱敏的内容"
        parts = "、".join(f"{name} {count} 处" for name, count in sorted(self.rules.items()))
        return f"已脱敏 {self.total_replacements} 行：{parts}"


def looks_like_secret_assignment(line: str) -> bool:
    """True when the line assigns something to a credential-looking key.

    Kept for callers that want to flag a line without masking it.
    """
    return _mask_credential_assignments(line)[1] > 0
