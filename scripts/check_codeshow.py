#!/usr/bin/env python3
"""
CodeShow (GAS + Vue 3 SPA) automated guard script.

Checks Index.html for known GAS HtmlService / iframe / Vue mount failure modes:
1. HTML tag balance and GAS template scriptlet isolation
2. Raw '<' or '->' inside HTML/Vue template attributes
3. Forbidden '</' patterns and 'document.write' inside <script> blocks
4. Unprotected localStorage/sessionStorage accesses outside try { ... } catch
5. macOS JavaScriptCore (jsc) syntax validation + simulated GAS blocked-storage Vue mount
"""

from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT_DIR = Path(__file__).resolve().parent.parent
INDEX_PATH = ROOT_DIR / "Index.html"
JSC_CANDIDATES = [
    "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc",
    shutil.which("jsc") or "",
]

# Legacy attribute expression present before Carbon long-line refactor; kept explicit
# so existing untouched markup passes while new raw '<' in attributes are blocked.
ALLOWED_LEGACY_ATTR_LT = {'v-if="idx < filteredGroupedChapters.length - 1"'}

# Existing single-tag regex replacements in Index.html that do not open/close arbitrary tags.
ALLOWED_SCRIPT_CLOSING_FRAGMENTS = (
    '<mark class="search-highlight">$1</mark>',
    '<mark class="code-hl-token">$1</mark>',
)

ATTR_KV_RE = re.compile(
    r'([^\s=/>]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')',
    re.DOTALL,
)


def find_jsc() -> str:
    for path in JSC_CANDIDATES:
        if path and Path(path).is_file():
            return path
    return ""


def check_html_structure(html_text: str) -> list[str]:
    errors: list[str] = []

    class TagBalanceParser(HTMLParser):
        VOID_TAGS = {
            "meta", "link", "br", "hr", "img", "input", "source",
            "wbr", "area", "base", "col", "embed", "param", "track",
        }

        def __init__(self) -> None:
            super().__init__(convert_charrefs=False)
            self.stack: list[tuple[str, int]] = []
            self.script_count = 0

        def handle_starttag(self, tag: str, attrs) -> None:
            t = tag.lower()
            if t == "script":
                self.script_count += 1
            if t not in self.VOID_TAGS:
                ln, _ = self.getpos()
                self.stack.append((t, ln))

        def handle_endtag(self, tag: str) -> None:
            t = tag.lower()
            if t in self.VOID_TAGS:
                return
            ln, _ = self.getpos()
            if not self.stack:
                errors.append(f"Line {ln}: unexpected closing tag </{t}>")
                return
            top, top_ln = self.stack.pop()
            if top != t:
                errors.append(
                    f"Line {ln}: mismatched closing tag </{t}> (expected </{top}> opened at line {top_ln})"
                )

    parser = TagBalanceParser()
    parser.feed(html_text)
    parser.close()

    if parser.stack:
        leftover = ", ".join(f"<{t}>@L{ln}" for t, ln in parser.stack)
        errors.append(f"Unclosed HTML tags: {leftover}")

    if html_text.count("<html") != 1 or html_text.count("</html>") != 1:
        errors.append("Expected exactly one <html> and one </html> tag")
    if parser.script_count < 3:
        errors.append(f"Unexpectedly low <script> tag count: {parser.script_count}")

    # Ensure GAS scriptlets only appear on the expected __INITIAL_SERVER_DATA__ line.
    for idx, line in enumerate(html_text.splitlines(), 1):
        if "<?" in line or "?>" in line:
            if "__INITIAL_SERVER_DATA__" not in line:
                errors.append(f"Line {idx}: unexpected GAS scriptlet tag outside __INITIAL_SERVER_DATA__")

    return errors


def check_template_attributes(html_text: str) -> list[str]:
    errors: list[str] = []
    app_idx = html_text.find('id="app"')
    if app_idx == -1:
        return ['Could not locate id="app" container in Index.html']
    main_script_idx = html_text.find("<script>", app_idx)
    if main_script_idx == -1:
        return ["Could not locate main Vue <script> block after #app"]

    tpl_part = html_text[:main_script_idx]

    class RawAttrScanner(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=False)

        def handle_starttag(self, tag: str, attrs) -> None:
            raw_tag = self.get_starttag_text() or ""
            ln, _ = self.getpos()
            for m in ATTR_KV_RE.finditer(raw_tag):
                attr_name = m.group(1)
                attr_val = m.group(2) if m.group(2) is not None else m.group(3)
                full_kv = f'{attr_name}="{attr_val}"'

                if "->" in attr_val:
                    errors.append(
                        f'Line {ln} <{tag} {attr_name}=...>: contains raw "->" in HTML attribute (use "➜" instead)'
                    )

                if "<" in attr_val:
                    if full_kv in ALLOWED_LEGACY_ATTR_LT:
                        continue
                    # Allow '<=' comparisons in Vue directives, block bare '<' (e.g., '< 12', 'i < 5', '<tag>')
                    cleaned = attr_val.replace("<=", "")
                    if "<" in cleaned:
                        errors.append(
                            f'Line {ln} <{tag} {attr_name}=...>: contains raw "<" in HTML attribute '
                            "(use a Vue computed property or &lt; entity)"
                        )

    scanner = RawAttrScanner()
    scanner.feed(tpl_part)
    scanner.close()
    return errors


def iter_script_blocks(html_text: str):
    for m in re.finditer(r"<script(?:\s+[^>]*)?>(.*?)</script>", html_text, re.DOTALL | re.IGNORECASE):
        start_line = html_text[:m.start(1)].count("\n") + 1
        yield start_line, m.group(1)


def check_script_html_hazards(html_text: str) -> list[str]:
    errors: list[str] = []
    for start_line, body in iter_script_blocks(html_text):
        for offset, line in enumerate(body.splitlines()):
            ln = start_line + offset
            stripped = line.strip()
            if stripped.startswith("//"):
                continue
            if re.search(r"\bdocument\.write(?:ln)?\b", line):
                errors.append(f"Line {ln}: forbidden document.write/writeln inside <script>")
            if "<\\/" in line:
                errors.append(f"Line {ln}: forbidden escaped closing tag '<\\/' inside <script>")
            if "</" in line:
                if not any(allowed in line for allowed in ALLOWED_SCRIPT_CLOSING_FRAGMENTS):
                    errors.append(
                        f"Line {ln}: forbidden '</' inside <script> ({stripped[:80]}); use pure DOM APIs instead"
                    )
    return errors


def find_unguarded_storage_calls(script_text: str, start_line: int) -> list[int]:
    """
    Lightweight JS lexical scanner tracking string literals, comments, template literals,
    regex literals, and brace scopes to flag localStorage/sessionStorage outside try { ... }.
    """
    n = len(script_text)
    i = 0
    line = start_line
    brace_stack: list[bool] = []  # True if the '{' opened a try-block
    try_depth = 0
    pending_try = False
    last_sig_token = ""
    tpl_brace_stack: list[int] = []  # brace stack sizes when entering ${...} inside backticks
    bad_lines: list[int] = []

    REGEX_PREV_TOKENS = {
        "", "=", "(", "[", "{", ",", ";", ":", "!", "~", "?", "&", "|", "^",
        "+", "-", "*", "/", "%", "<", ">", "return", "throw", "case", "else",
        "typeof", "void", "delete", "await", "yield", "=>",
    }

    def scan_template_text(pos: int, cur_line: int) -> tuple[int, int, bool]:
        """Scan inside `...` until closing ` or unescaped ${. Returns (next_pos, line, hit_expr)."""
        while pos < n:
            ch = script_text[pos]
            if ch == "\n":
                cur_line += 1
                pos += 1
            elif ch == "\\":
                if pos + 1 < n and script_text[pos + 1] == "\n":
                    cur_line += 1
                pos += 2
            elif ch == "`":
                return pos + 1, cur_line, False
            elif ch == "$" and pos + 1 < n and script_text[pos + 1] == "{":
                return pos + 2, cur_line, True
            else:
                pos += 1
        return pos, cur_line, False

    while i < n:
        ch = script_text[i]

        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch.isspace():
            i += 1
            continue

        # Line comment
        if ch == "/" and i + 1 < n and script_text[i + 1] == "/":
            i += 2
            while i < n and script_text[i] != "\n":
                i += 1
            continue

        # Block comment
        if ch == "/" and i + 1 < n and script_text[i + 1] == "*":
            i += 2
            while i < n:
                if script_text[i] == "\n":
                    line += 1
                elif script_text[i] == "*" and i + 1 < n and script_text[i + 1] == "/":
                    i += 2
                    break
                i += 1
            continue

        # Single / Double quoted strings
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                c = script_text[i]
                if c == "\n":
                    line += 1
                if c == "\\":
                    if i + 1 < n and script_text[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                i += 1
                if c == quote:
                    break
            last_sig_token = "STR"
            pending_try = False
            continue

        # Template literal start
        if ch == "`":
            i, line, hit_expr = scan_template_text(i + 1, line)
            if hit_expr:
                tpl_brace_stack.append(len(brace_stack))
                brace_stack.append(False)
                last_sig_token = "{"
            else:
                last_sig_token = "STR"
            pending_try = False
            continue

        # Regex literal vs division '/'
        if ch == "/" and last_sig_token in REGEX_PREV_TOKENS:
            i += 1
            in_class = False
            while i < n:
                c = script_text[i]
                if c == "\n":
                    break
                if c == "\\":
                    i += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    i += 1
                    while i < n and script_text[i].isalpha():
                        i += 1
                    break
                i += 1
            last_sig_token = "REGEX"
            pending_try = False
            continue

        # Identifiers
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            while i < n and (script_text[i].isalnum() or script_text[i] in ("_", "$")):
                i += 1
            ident = script_text[start:i]
            if ident in ("localStorage", "sessionStorage") and try_depth == 0:
                if line not in bad_lines:
                    bad_lines.append(line)
            pending_try = ident == "try"
            last_sig_token = ident
            continue

        # Numbers
        if ch.isdigit():
            while i < n and (script_text[i].isalnum() or script_text[i] in (".", "_")):
                i += 1
            last_sig_token = "NUM"
            pending_try = False
            continue

        # Braces
        if ch == "{":
            is_try = pending_try
            brace_stack.append(is_try)
            if is_try:
                try_depth += 1
            pending_try = False
            last_sig_token = "{"
            i += 1
            continue

        if ch == "}":
            if tpl_brace_stack and len(brace_stack) - 1 == tpl_brace_stack[-1]:
                tpl_brace_stack.pop()
                brace_stack.pop()
                i, line, hit_expr = scan_template_text(i + 1, line)
                if hit_expr:
                    tpl_brace_stack.append(len(brace_stack))
                    brace_stack.append(False)
                    last_sig_token = "{"
                else:
                    last_sig_token = "STR"
                pending_try = False
                continue

            if brace_stack:
                was_try = brace_stack.pop()
                if was_try:
                    try_depth -= 1
            pending_try = False
            last_sig_token = "}"
            i += 1
            continue

        # Multi-char punctuation relevant to regex context detection
        if ch == "=" and i + 1 < n and script_text[i + 1] == ">":
            last_sig_token = "=>"
            pending_try = False
            i += 2
            continue

        last_sig_token = ch
        pending_try = False
        i += 1

    return bad_lines


def check_storage_try_guards(html_text: str) -> list[str]:
    errors: list[str] = []
    for start_line, body in iter_script_blocks(html_text):
        for bad_ln in find_unguarded_storage_calls(body, start_line):
            errors.append(
                f"Line {bad_ln}: unguarded localStorage/sessionStorage outside try {{ ... }} catch "
                "(use safeGetStorage/safeSetStorage)"
            )
    return errors


def check_jsc_and_gas_sandbox_mount(html_text: str) -> tuple[list[str], str]:
    jsc = find_jsc()
    if not jsc:
        return ["macOS JavaScriptCore (jsc) binary not found; cannot verify JS syntax and mount"], ""

    scripts = [body for _, body in iter_script_blocks(html_text)]
    if not scripts:
        return ["No inline <script> blocks found"], ""

    errors: list[str] = []
    info = ""

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)

        # 1. Syntax check every inline <script> (substituting GAS template tag)
        for idx, raw_body in enumerate(scripts):
            body = raw_body.replace(
                "<?!= typeof serverInitialData !== 'undefined' ? serverInitialData : 'null' ?>",
                "null",
            )
            if "<?" in body or "?>" in body:
                errors.append(f"Script #{idx}: unresolved GAS tag found during jsc syntax check")
                continue
            js_file = tmp / f"script_{idx}.js"
            js_file.write_text(body, encoding="utf-8")
            syntax_runner = tmp / f"syntax_{idx}.js"
            syntax_runner.write_text(
                f'const err = checkSyntax("{js_file.as_posix()}");\n'
                'if (err !== undefined) { print("SYNTAX_ERR:" + err); quit(1); }\n',
                encoding="utf-8",
            )
            res = subprocess.run([jsc, str(syntax_runner)], capture_output=True, text=True)
            if res.returncode != 0:
                errors.append(f"Script #{idx} syntax check failed: {(res.stdout + res.stderr).strip()}")

        if errors:
            return errors, ""

        # 2. Simulated GAS blocked-storage mount check on main Vue app script (last inline script)
        main_js = scripts[-1]
        harness = r"""
var window = this;
window.innerWidth = 1280;
window.innerHeight = 800;
window.__INITIAL_SERVER_DATA__ = null;
window.__PRISM_CDN__ = "https://cdn";
window.addEventListener = function() {};
window.removeEventListener = function() {};
var console = { log: function() {}, warn: function() {}, error: function() {} };
var blockedStorage = {
  getItem: function() { throw new Error("SecurityError: Blocked in GAS iframe"); },
  setItem: function() { throw new Error("SecurityError: Blocked in GAS iframe"); },
  removeItem: function() { throw new Error("SecurityError: Blocked in GAS iframe"); },
  clear: function() { throw new Error("SecurityError: Blocked in GAS iframe"); }
};
var localStorage = blockedStorage;
var sessionStorage = blockedStorage;
window.localStorage = blockedStorage;
window.sessionStorage = blockedStorage;
var navigator = { userAgent: "JSC-GAS-Test" };
var document = {
  addEventListener: function() {},
  removeEventListener: function() {},
  querySelector: function() { return null; },
  querySelectorAll: function() { return []; },
  getElementById: function() { return null; },
  createElement: function() {
    return {
      style: { setProperty: function() {} },
      classList: { add: function() {}, remove: function() {} },
      setAttribute: function() {},
      appendChild: function() {},
      addEventListener: function() {},
      getContext: function() { return { clearRect: function(){}, fillRect: function(){}, beginPath: function(){}, moveTo: function(){}, lineTo: function(){}, stroke: function(){} }; }
    };
  },
  createTextNode: function(t) { return { nodeType: 3, nodeValue: t }; },
  head: { appendChild: function() {} },
  body: { appendChild: function() {}, removeChild: function() {} }
};
var setTimeout = function() { return 1; };
var clearTimeout = function() {};
var setInterval = function() { return 1; };
var clearInterval = function() {};
var requestAnimationFrame = function() {};
var ResizeObserver = function() { return { observe: function(){}, disconnect: function(){} }; };
var _computeds = [];
var _mountedFns = [];
var _mountCalled = false;
var Vue = {
  createApp: function(opts) {
    var ret = opts.setup();
    for (var i = 0; i < _computeds.length; i++) {
      var _ = _computeds[i].value;
    }
    for (var j = 0; j < _mountedFns.length; j++) {
      _mountedFns[j]();
    }
    var keyCount = Object.keys(ret).length;
    return {
      mount: function(sel) {
        _mountCalled = true;
        print("GAS_SANDBOX_MOUNT_OK keys=" + keyCount + " computeds=" + _computeds.length + " target=" + sel);
      }
    };
  },
  ref: function(v) { return { value: v }; },
  reactive: function(v) { return v; },
  computed: function(fn) {
    var box = { get value() { return fn(); } };
    _computeds.push(box);
    return box;
  },
  onMounted: function(fn) { _mountedFns.push(fn); },
  watch: function() {},
  nextTick: function() { return Promise.resolve(); }
};
"""
        mount_file = tmp / "gas_mount_check.js"
        mount_file.write_text(
            harness + "\n" + main_js + "\nif (!_mountCalled) { throw new Error('mount(#app) was never called'); }\n",
            encoding="utf-8",
        )
        res = subprocess.run([jsc, str(mount_file)], capture_output=True, text=True)
        out = (res.stdout + "\n" + res.stderr).strip()
        if res.returncode != 0 or "GAS_SANDBOX_MOUNT_OK" not in out:
            errors.append(f"Simulated GAS sandbox mount failed:\n{out}")
        else:
            for line in out.splitlines():
                if "GAS_SANDBOX_MOUNT_OK" in line:
                    info = line.strip()
                    break

    return errors, info


def run_all_checks(html_text: str) -> tuple[bool, list[str], str]:
    all_errors: list[str] = []

    for label, errs in (
        ("HTML Structure", check_html_structure(html_text)),
        ("HTML Attribute Guards", check_template_attributes(html_text)),
        ("Script HTML Hazards", check_script_html_hazards(html_text)),
        ("Storage try/catch Guards", check_storage_try_guards(html_text)),
    ):
        if errs:
            all_errors.extend(f"[{label}] {e}" for e in errs)

    jsc_errs, jsc_info = check_jsc_and_gas_sandbox_mount(html_text)
    if jsc_errs:
        all_errors.extend(f"[JSC / GAS Mount] {e}" for e in jsc_errs)

    return len(all_errors) == 0, all_errors, jsc_info


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else INDEX_PATH
    if not target.is_file():
        print(f"FAIL: target file not found: {target}", file=sys.stderr)
        return 1

    html_text = target.read_text(encoding="utf-8")
    ok, errors, jsc_info = run_all_checks(html_text)

    if ok:
        print(f"PASS [HTML Structure]: balanced tags & clean GAS scriptlet")
        print(f"PASS [HTML Attribute Guards]: no raw '<' or '->' in template attributes")
        print(f"PASS [Script HTML Hazards]: no document.write or forbidden '</' inside <script>")
        print(f"PASS [Storage Guards]: all localStorage/sessionStorage inside try/catch")
        print(f"PASS [JSC / GAS Mount]: {jsc_info}")
        return 0

    print(f"FAIL: {len(errors)} issue(s) found in {target}:", file=sys.stderr)
    for err in errors:
        print(f"  - {err}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
