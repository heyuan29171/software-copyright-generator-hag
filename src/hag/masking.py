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
        "auth",
        "oauth",
        "credential",
        "credentials",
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
_QUOTE_CHARS = frozenset({"'", '"', "`"})
_LEADING_ASSIGNMENT_RE = re.compile(
    r"""^(?:["'][A-Za-z_][A-Za-z0-9_.-]*["']|[A-Za-z_][A-Za-z0-9_.-]*)"""
    r"""\s*[:=](?!=)"""
)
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


_ATTRIBUTE_SECRET_MARKERS = _PASSWORD_WORDS | {"secret", "token", "key"}


def _looks_like_attribute_chain(
    value: str, key: str, *, spaced_equals: bool = False
) -> bool:
    if not _DOTTED_IDENTIFIER_RE.fullmatch(value):
        return False
    if value.startswith("eyJ"):
        return False
    segments = value.split(".")
    lowered = [segment.lower() for segment in segments]
    if any(re.search(r"[a-z][A-Z]", segment) for segment in segments):
        return True
    if any(segment in _CODE_RECEIVERS for segment in lowered):
        return True
    key_nouns = _credential_nouns(key)
    if any(segment in key_nouns for segment in lowered):
        return True
    if len(segments) >= 3:
        return not any(
            segment in _ATTRIBUTE_SECRET_MARKERS for segment in lowered[1:-1]
        )
    if len(segments) == 2:
        return not (key.isupper() and not spaced_equals)
    return False


def _starts_line_comment(text: str, index: int) -> bool:
    if index == 0:
        return True
    previous = text[index - 1]
    return previous.isspace() or previous in ";,(){}[]="


def _scan_prefix_context(prefix: str) -> tuple[int, bool]:
    depth = 0
    quote: str | None = None
    block_comment = False
    line_comment = False
    index = 0
    while index < len(prefix):
        char = prefix[index]
        if line_comment:
            if char in "([{":
                depth += 1
            elif char in ")]}" and depth > 0:
                depth -= 1
            index += 1
            continue
        if block_comment:
            if prefix.startswith("*/", index):
                block_comment = False
                index += 2
                continue
            if char in "([{":
                depth += 1
            elif char in ")]}" and depth > 0:
                depth -= 1
            index += 1
            continue
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if prefix.startswith(quote, index):
                index += len(quote)
                quote = None
                continue
            index += 1
            continue
        if prefix.startswith("/*", index):
            block_comment = True
            index += 2
            continue
        if prefix.startswith("//", index) and _starts_line_comment(prefix, index):
            line_comment = True
            index += 2
            continue
        if char == "#" and _starts_line_comment(prefix, index):
            line_comment = True
            index += 1
            continue
        if prefix.startswith("--", index) and _starts_line_comment(prefix, index):
            line_comment = True
            index += 2
            continue
        if char in _QUOTE_CHARS:
            if prefix.startswith(char * 3, index):
                quote = char * 3
                index += 3
                continue
            quote = char
            index += 1
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}" and depth > 0:
            depth -= 1
        index += 1
    return depth, quote is not None


@dataclass(frozen=True, slots=True)
class _QuotedLiteral:
    prefix: str
    opener: str
    closer: str
    content: str
    end: int
    is_fstring: bool = False
    is_backtick: bool = False


def _quote_opener_at(line: str, index: int) -> tuple[str, str, bool] | None:
    if index >= len(line):
        return None
    if line[index] == "\\":
        if index + 1 >= len(line) or line[index + 1] not in _QUOTE_CHARS:
            return None
        quote = line[index + 1]
        escaped = "\\" + quote
        delimiter = escaped * 3 if line.startswith(escaped * 3, index) else escaped
        return delimiter, quote, True
    if line[index] in _QUOTE_CHARS:
        quote = line[index]
        delimiter = quote * 3 if line.startswith(quote * 3, index) else quote
        return delimiter, quote, False
    return None


def _read_quoted_value(line: str, start: int) -> _QuotedLiteral | None:
    prefix = ""
    quote_pos = start
    for prefix_len in (2, 1):
        if line[start : start + prefix_len].lower() not in _STRING_PREFIXES:
            continue
        candidate_pos = start + prefix_len
        if _quote_opener_at(line, candidate_pos) is not None:
            prefix = line[start:candidate_pos]
            quote_pos = candidate_pos
            break
    opener = _quote_opener_at(line, quote_pos)
    if opener is None:
        return None
    delimiter, quote, escaped = opener
    content_start = quote_pos + len(delimiter)
    if escaped:
        close = line.find(delimiter, content_start)
        if close != -1:
            return _QuotedLiteral(
                prefix,
                delimiter,
                delimiter,
                line[content_start:close],
                close + len(delimiter),
                is_fstring="f" in prefix.lower(),
                is_backtick=quote == "`",
            )
        return _QuotedLiteral(
            prefix,
            delimiter,
            "",
            line[content_start:],
            len(line),
            is_fstring="f" in prefix.lower(),
            is_backtick=quote == "`",
        )
    index = content_start
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if line.startswith(delimiter, index):
            return _QuotedLiteral(
                prefix,
                delimiter,
                delimiter,
                line[content_start:index],
                index + len(delimiter),
                is_fstring="f" in prefix.lower(),
                is_backtick=quote == "`",
            )
        index += 1
    return _QuotedLiteral(
        prefix,
        delimiter,
        "",
        line[content_start:],
        len(line),
        is_fstring="f" in prefix.lower(),
        is_backtick=quote == "`",
    )


def _read_balanced_parentheses(line: str, open_index: int) -> int | None:
    depth = 0
    quote: str | None = None
    index = open_index
    while index < len(line):
        char = line[index]
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in _QUOTE_CHARS:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return None


def _is_value_delimiter(line: str, index: int) -> bool:
    next_index = index + 1
    if next_index >= len(line):
        return True
    next_char = line[next_index]
    if next_char.isspace() or next_char in ")]}":
        return True
    rest = line[next_index:]
    if rest.startswith(("/*", "//", "--")) or next_char == "#":
        return True
    return bool(_LEADING_ASSIGNMENT_RE.match(rest))


def _read_unquoted_value(
    line: str,
    start: int,
    *,
    in_quote: bool,
    is_query: bool,
    prefix_depth: int,
) -> tuple[str, int, bool]:
    if line.startswith("${{", start):
        close = line.find("}}", start + 3)
        end = len(line) if close == -1 else close + 2
        return line[start:end], end, False
    if line.startswith("$(", start):
        end = _read_balanced_parentheses(line, start + 1)
        if end is None:
            end = len(line)
        return line[start:end], end, False
    index = start
    depth = 0
    code_expression_hint = False
    while index < len(line):
        char = line[index]
        if char.isspace():
            break
        if is_query and char == "&":
            break
        if depth == 0:
            if char == "/" and index + 1 < len(line) and line[index + 1] == "*":
                break
            if char == "*" and index + 1 < len(line) and line[index + 1] == "/":
                break
            if (
                char == "/"
                and index + 1 < len(line)
                and line[index + 1] == "/"
                and (index + 2 >= len(line) or line[index + 2].isspace())
            ):
                break
            if char in ";," and _is_value_delimiter(line, index):
                break
        if char in _QUOTE_CHARS:
            if in_quote:
                break
            if depth > 0:
                code_expression_hint = True
            break
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth > 0:
                depth -= 1
            elif prefix_depth > 0:
                break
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
        elif char in _QUOTE_CHARS:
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


def _is_env_reference_literal(value: str, key: str) -> bool:
    candidate = value.strip()
    if not candidate:
        return False
    if candidate.startswith("${{") and candidate.endswith("}}"):
        inner = candidate[3:-2].strip()
        return bool(inner) and not any(q in inner for q in _QUOTE_CHARS)
    if candidate.startswith("{{") and candidate.endswith("}}"):
        inner = candidate[2:-2].strip()
        return bool(inner) and not any(q in inner for q in _QUOTE_CHARS)
    if candidate.startswith("${") and candidate.endswith("}"):
        inner = candidate[2:-1].strip()
        return bool(_IDENTIFIER_RE.fullmatch(inner))
    if candidate.startswith("$(") and candidate.endswith(")"):
        inner = candidate[2:-1].strip()
        return bool(inner) and not any(q in inner for q in _QUOTE_CHARS)
    if candidate.startswith("$env:"):
        return bool(_IDENTIFIER_RE.fullmatch(candidate[5:]))
    if (
        len(candidate) >= 2
        and candidate.startswith("%")
        and candidate.endswith("%")
    ):
        return _looks_like_env_reference(candidate[1:-1], key)
    if candidate.startswith("$"):
        return _looks_like_env_reference(candidate[1:], key)
    return False


def _find_matching_brace(text: str, start: int) -> int | None:
    depth = 1
    quote: str | None = None
    index = start
    while index < len(text):
        char = text[index]
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in _QUOTE_CHARS:
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return None


def _is_pure_variable_expression(expression: str) -> bool:
    candidate = expression.strip()
    if not candidate or any(q in candidate for q in _QUOTE_CHARS):
        return False
    cut = len(candidate)
    for marker in ("!", ":"):
        position = candidate.find(marker)
        if position != -1:
            cut = min(cut, position)
    candidate = candidate[:cut].strip()
    if not candidate:
        return False
    return bool(
        re.fullmatch(
            r"[A-Za-z_$][A-Za-z0-9_$]*(?:\s*\.\s*[A-Za-z_][A-Za-z0-9_]*)*",
            candidate,
        )
    )


def _is_pure_interpolation_template(content: str, opener: str) -> bool:
    index = 0
    saw_expression = False
    while index < len(content):
        if content[index].isspace():
            index += 1
            continue
        if opener == "{" and content.startswith("{{", index):
            return False
        if not content.startswith(opener, index):
            return False
        expression_start = index + len(opener)
        expression_end = _find_matching_brace(content, expression_start)
        if expression_end is None:
            return False
        expression = content[expression_start : expression_end - 1]
        if not _is_pure_variable_expression(expression):
            return False
        saw_expression = True
        index = expression_end
    return saw_expression


def _is_pure_template_literal(content: str, literal: _QuotedLiteral) -> bool:
    if literal.is_backtick:
        return _is_pure_interpolation_template(content, "${")
    if literal.is_fstring:
        return _is_pure_interpolation_template(content, "{")
    return False


def _rest_allows_mask(rest: str, *, is_query: bool) -> bool:
    if not rest:
        return True
    if is_query and rest.startswith("&"):
        return True
    if rest[0] in _QUOTE_CHARS:
        return True
    trimmed = rest.lstrip()
    if not trimmed:
        return True
    if trimmed.startswith(("#", "//", "--", "/*", "*/", ";", ",")):
        return True
    if _LEADING_ASSIGNMENT_RE.match(trimmed):
        return True
    if trimmed[0] in ")]}":
        return True
    for opener, closer in (("(", ")"), ("[", "]")):
        if trimmed.startswith(opener):
            closing = trimmed.find(closer, 1)
            if closing != -1:
                return bool(trimmed[1:closing].strip())
            return bool(trimmed[1:].strip())
    return False


def _should_mask_unquoted_value(
    key: str,
    value: str,
    rest: str,
    *,
    spaced_equals: bool = False,
    is_query: bool = False,
    code_expression_hint: bool = False,
) -> bool:
    if code_expression_hint or not value or _is_masked_token(value):
        return False
    if not _rest_allows_mask(rest, is_query=is_query):
        return False
    normalized = value.strip(".,;:!?)]}").lower()
    if normalized in _NON_SECRET_VALUES:
        return False
    if value.startswith(("$", "%")):
        return not _is_env_reference_literal(value, key)
    if _NUMERIC_RE.fullmatch(normalized):
        return True
    if value[0] in "([{":
        return False
    if value.lower() in _STRING_PREFIXES and rest.lstrip()[:1] in _QUOTE_CHARS:
        return False
    expression_head = _balanced_expression_head(value)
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
    if _DOTTED_IDENTIFIER_RE.fullmatch(value):
        if is_query:
            return True
        return not _looks_like_attribute_chain(
            value, key, spaced_equals=spaced_equals
        )
    if _IDENTIFIER_RE.fullmatch(value):
        return not _looks_like_reference_identifier(value, key)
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
        prefix_depth, in_quote = _scan_prefix_context(line[: match.start()])
        separator = match.group("sep")
        before_separator = line[match.end("key") : match.start("sep")]
        after_separator = line[match.end("sep") : value_start]
        spaced_equals = separator == "=" and bool(before_separator or after_separator)
        replacement: str | None = None
        end = value_start
        quoted = _read_quoted_value(line, value_start)
        if quoted is not None:
            inner = quoted.content
            if (
                inner
                and not _is_masked_token(inner)
                and not _is_env_reference_literal(inner, key)
                and not _is_pure_template_literal(inner, quoted)
            ):
                replacement = (
                    f"{prefix}{quoted.prefix}{quoted.opener}****{quoted.closer}"
                )
                end = quoted.end
        else:
            value, value_end, code_hint = _read_unquoted_value(
                line,
                value_start,
                in_quote=in_quote,
                is_query=is_query,
                prefix_depth=prefix_depth,
            )
            rest = line[value_end:]
            if value and _should_mask_unquoted_value(
                key,
                value,
                rest,
                spaced_equals=spaced_equals,
                is_query=is_query,
                code_expression_hint=code_hint,
            ):
                replacement = f"{prefix}****"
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
            r"\b(?:(?:sk|pk|ghp|gho|ghs|ghu|ghr|github_pat|glpat|xox[baprs])[-_][A-Za-z0-9_-]{8,}"
            r"|(?:AKIA|ASIA)[A-Z0-9]{12,})\b"
        ),
        "****",
    ),
    MaskRule(
        "本机账户路径",
        re.compile(
            r"""(?i)(?<![\w.-])(?P<root>(?:[a-z]:[\\/]+Users|/Users|/home)[\\/]+)"""
            r"""[^\\/"'\r\n<>:]+(?=[\\/])"""
        ),
        r"\g<root>****",
    ),
    MaskRule(
        "JWT",
        re.compile(
            r"\beyJ[A-Za-z0-9_+/-]{4,}\.[A-Za-z0-9_+/-]{4,}\."
            r"[A-Za-z0-9_+/-]*={0,2}(?![A-Za-z0-9_+/=-])"
        ),
        "****",
    ),
    MaskRule(
        "认证头",
        re.compile(
            r"""(?i)(?P<key_prefix>"""
            r"""(?:\[\s*(?P<key_q1>["'`]?)\bAuthorization(?P=key_q1)\s*\]"""
            r"""|(?P<key_q2>["'`]?)\bAuthorization(?P=key_q2)))"""
            r"""(?P<sep>\s*(?:[:=]|,)\s*)(?P<value_quote>["'`]?)"""
            r"""(?P<scheme>Bearer|Basic|Token)(?P<scheme_sep>\s+)"""
            r"""(?P<token>[^\s"'`,;}\]\)&]+)(?P=value_quote)"""
        ),
        r"\g<key_prefix>\g<sep>\g<value_quote>\g<scheme>\g<scheme_sep>****\g<value_quote>",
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
        "身份证号",
        re.compile(
            r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])"
            r"(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
        ),
        "******************",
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


_PRIVATE_BLOCK = re.compile(r"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY)-----")


def mask_source(text: str, path: str, report: MaskReport) -> str:
    """Redact complete literals and blocks before line wrapping.

    The report records locations and rule names only, never the original values.
    An unterminated key block must not let its remaining lines reach the PDF.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    replacements: list[tuple[int, int, str]] = []
    for start in _PRIVATE_BLOCK.finditer(text):
        marker = f"-----END {start[1]}-----"
        end = text.find(marker, start.end())
        if end < 0:
            raise ValueError("检测到未闭合的私钥块，请移除该块或排除此文件")
        replacements.append((start.start(), end + len(marker), "私钥块"))

    for match in _ASSIGNMENT_RE.finditer(text):
        key = match.group("key")
        if not _is_credential_key(key):
            continue
        literal = _read_quoted_value(text, match.end())
        if literal is None or not literal.content:
            continue
        if "\n" not in literal.content and "\n" not in match.group():
            continue
        if not literal.closer:
            raise ValueError("检测到未闭合的多行凭据，请检查或排除此文件")
        if (_is_masked_token(literal.content) or _is_env_reference_literal(literal.content, key)
                or _is_pure_template_literal(literal.content, literal)):
            continue
        first = match.end() + len(literal.prefix) + len(literal.opener)
        replacements.append((first, literal.end - len(literal.closer), "跨行凭据"))

    pieces: list[str] = []
    cursor = 0
    for start, end, rule in sorted(replacements, key=lambda item: (item[0], -item[1])):
        if start < cursor:
            if end > cursor:
                raise ValueError("检测到重叠凭据，请检查或排除此文件")
            continue
        pieces.extend((text[cursor:start], "****"))
        report.record(path, text.count("\n", 0, start) + 1, [rule])
        cursor = end
    pieces.append(text[cursor:])

    lines: list[str] = []
    for line_no, line in enumerate("".join(pieces).split("\n"), start=1):
        masked, fired = mask_line(line)
        if fired:
            report.record(path, line_no, fired)
        lines.append(masked)
    return "\n".join(lines)


def looks_like_secret_assignment(line: str) -> bool:
    """True when the line assigns something to a credential-looking key.

    Kept for callers that want to flag a line without masking it.
    """
    return _mask_credential_assignments(line)[1] > 0
