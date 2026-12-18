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
)
_STRING_PREFIXES = frozenset({"f", "r", "b", "u", "br", "rb", "fr", "rf", "t"})
_ALLOWED_TRAILING = frozenset({",", ";", ")", "]", "}", '"', "'"})
_LEADING_ASSIGNMENT_RE = re.compile(
    r"""^[A-Za-z_][A-Za-z0-9_.-]*\s*[:=](?!=)"""
)

_ASSIGNMENT_RE = re.compile(
    r"""(?<![\w.$])(?P<q>["']?)(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)(?P=q)"""
    r"""\s*(?P<sep>[:=])(?!=)\s*(?P<value>"[^"\n]*"|'[^'\n]*'|[^\s"'`;,()\[\]{}]+)"""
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


def _is_masked_token(value: str) -> bool:
    trimmed = value.strip()
    return bool(trimmed) and trimmed.strip("*") == ""


def _should_mask_unquoted_value(key: str, value: str, rest: str) -> bool:
    if not value or _is_masked_token(value):
        return False
    normalized = value.strip(".,;:!?").lower()
    if normalized in _NON_SECRET_VALUES:
        return False
    if _NUMERIC_RE.fullmatch(normalized):
        return False
    if rest:
        if rest[0] in _ALLOWED_TRAILING:
            if rest[0] in {'"', "'"} and value.lower() in _STRING_PREFIXES:
                return False
        elif not rest.startswith(("#", "//", "--")) and not _LEADING_ASSIGNMENT_RE.match(rest):
            return False
    if _IDENTIFIER_RE.fullmatch(value):
        lowered = value.lower()
        if lowered in _CODE_RECEIVERS:
            return False
        if lowered.startswith(_REFERENCE_PREFIXES):
            return False
        if lowered.endswith(_REFERENCE_SUFFIXES):
            return False
        key_words = _split_key_words(key)
        last = key_words[-1] if key_words else ""
        if last and (lowered == last or lowered.startswith(last + "_")):
            return False
        return True
    if _DOTTED_IDENTIFIER_RE.fullmatch(value):
        return value.split(".", 1)[0].lower() not in _CODE_RECEIVERS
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
        value = match.group("value")
        value_start = match.start("value") - match.start()
        prefix = match.group(0)[:value_start]
        replacement: str | None = None
        if value.startswith(('"', "'")):
            quote = value[0]
            inner = value[1:-1]
            if inner and not _is_masked_token(inner):
                replacement = f"{prefix}{quote}****{quote}"
        else:
            preceding = line[match.start() - 1] if match.start() > 0 else ""
            suffix = ""
            candidate = value
            if preceding in {"?", "&"} and "&" in value:
                candidate, suffix = value.split("&", 1)
                suffix = "&" + suffix
            rest = line[match.end() :].lstrip()
            if _should_mask_unquoted_value(key, candidate, rest):
                if suffix:
                    masked_suffix, _ = _mask_credential_assignments(suffix)
                    replacement = f"{prefix}****{masked_suffix}"
                else:
                    replacement = f"{prefix}****"
        if replacement is None:
            position = match.start("key") + 1
            continue
        pieces.append(line[cursor : match.start()])
        pieces.append(replacement)
        cursor = match.end()
        position = match.end()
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
