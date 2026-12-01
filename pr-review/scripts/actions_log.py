"""Extract line-addressable checkout and test evidence from GitCode job step logs."""
import re
from collections import Counter
from urllib.parse import urlsplit


ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
STAMP = re.compile(r"^(?:\[\d{4}[-/][^\]]{10,45}\]\s*)+(?:\[INFO\]\s*)?")
SHA = r"[0-9a-f]{40}"
SLUG = r"[\w.-]+/[\w.-]+"
CHECKOUT = re.compile(r"run git command --> git checkout (?:(?:--[\w-]+|-[bB] [\w./-]+) )*(refs/[\w./-]+|[0-9a-f]{7,40})$")
NODE = r"(?:[\w.-]+/)*[\w.-]+\.py(?:::[\w.-]+)+(?:\[[^\r\n\x00]{0,600}\])?"
STATUS = r"PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS"
END = rf"(?P<status>{STATUS})(?:\s+\[\s*\d+%\])?"
RESULT = re.compile(rf"(?P<node>{NODE})\s+{END}")
NODE_ONLY = re.compile(NODE)
STATUS_ONLY = re.compile(END)
# The GitCode runner sometimes concatenates pytest's SKIPPED label and wrap of its reason.
SKIP_LINE = re.compile(rf"(?:(?P<node>{NODE})\s+)?(?P<status>SKIPPED|XFAIL).*")
SUMMARY_FAILURE = re.compile(rf"(?P<status>FAILED|ERROR) (?P<node>{NODE})(?: - .*?)?")
FLAVOR_FOOTER = re.compile(r"=+ \[([\w.-]+)\] end of output \(rc=(-?\d+)\) =+")
TITAN_LOG = re.compile(r"^\[titan\] [\d :.,-]+ - [\w.]+ - (?:INFO|WARNING) - ")
FLAVOR_SKIP = re.compile(r"Skipping test ([\w.-]+) that requires \d+ gpus, because --ngpu arg is \d+")
FLAVOR_EMPTY = re.compile(r"No tests were run for --test_name '([\w.-]+)'(?: in test suite '[\w.,-]+')?\.")
FLAVOR_BODY = re.compile(r"\[([\w.-]+)\] (.+)")
FLAVOR_ZERO = "配方子命令 rc=0"
SENSITIVE_PARAM = re.compile(r"(?i)(?:token|password|secret|api[_-]?key)\s*[=:]|bearer\s|https?://[^\s/]+@")


def _line(raw):
    return STAMP.sub("", ANSI.sub("", raw)).strip()


def _origin(message):
    marker = "run git command --> git remote add origin "
    if message.startswith(marker):
        try:
            url = urlsplit(message[len(marker):])
        except ValueError:
            return ""
        name = url.path.strip("/").removesuffix(".git")
        if url.hostname == "gitcode.com" and re.fullmatch(SLUG, name):
            return name
        return ""  # A different or unrecognized origin resets the prior context.
    synced = re.fullmatch(rf"Syncing repository: ['\"]?({SLUG})['\"]?", message)
    return synced[1] if synced else None


def _checkout(filename, lines, repo):
    origin = None
    ref = None
    expect_sha = expect_moved = False
    evidence = []
    for n, line in enumerate(lines, 1):
        message = _line(line)
        if message.startswith(("No shell specified", "::debug::Script file created:", "##[group]Run ",
                               "repository dist full path is ", "run git command --> git init")):
            origin, ref, expect_sha, expect_moved = None, None, False, False
        new_origin = _origin(message)
        if new_origin is not None:
            origin, ref, expect_sha, expect_moved = new_origin, None, False, False
        if not origin or origin.casefold() != repo.casefold():
            continue
        match = CHECKOUT.fullmatch(message)
        if match:
            ref = match[1]
            evidence.append(f"{filename}:{n} checkout 目标 {ref}")
        if ref:
            output = message.removeprefix("run git command stdout --> ")
            moved = re.fullmatch(rf"HEAD is now at ({SHA})(?: .*)?", output)
            if (moved and expect_moved) or (expect_sha and re.fullmatch(SHA, output)):
                evidence.append(f"{filename}:{n} 实际 checkout SHA {(moved[1] if moved else output)}")
            expect_moved = bool(match)
            expect_sha = bool(re.fullmatch(r"""run git command --> git (?:rev-parse (?:--verify )?HEAD|log -1 --format=['"]?%H['"]?)""", message))
    return evidence


def _safe_node(node):
    base, bracket, param = node.partition("[")
    return base + "[参数已隐去]" if bracket and SENSITIVE_PARAM.search(param) else node


def _step_order(name):
    number = re.match(r"(\d+)_", name)
    return (int(number[1]) if number else float("inf"), name)


def summarize_log(logs, *, repo, case=None):
    """Summarize numbered step files; case selects a literal substring of a full test ID."""
    checkouts, examples = [], {}
    counts = Counter()
    first_failure = None
    totals = []
    for filename in sorted(logs, key=_step_order):
        lines = logs[filename].splitlines()
        checkout_step = "checkout" in filename.casefold()
        if checkout_step or filename == "job.log":
            checkouts.extend(_checkout(filename, lines, repo))
        if checkout_step:
            continue

        pending = None
        previous = ""
        recorded_failures = set()
        skipped_flavors = set()
        empty_flavor_block = None
        integration = "integration" in filename.casefold()
        for n, raw in enumerate(lines, 1):
            line = _line(raw)
            record = None
            if re.match(r"(?:\+ )?python[\d.]* (?:-m tests\.integration_tests\.run_tests|tests/integration_tests/run_tests\.py)(?: |$)", line):
                integration = True
            match = RESULT.fullmatch(line)
            if match:
                record = match["node"], match["status"]
            elif pending and (match := STATUS_ONLY.fullmatch(line)):
                record = pending, match["status"]
            elif (match := SKIP_LINE.fullmatch(line)) and (match["node"] or pending):
                record = match["node"] or pending, match["status"]
            elif (match := SUMMARY_FAILURE.fullmatch(line)):
                key = match["node"], match["status"]
                if key not in recorded_failures:
                    record = key
            elif (match := FLAVOR_FOOTER.fullmatch(line)):
                # The v0.4 runner emits one footer per config subprocess in a flavor.
                # Its wrapper can also print [OK] when the runner selected zero tests.
                if int(match[2]) != 0:
                    record = match[1], "FAILED"
                elif empty_flavor_block != match[1]:
                    record = match[1], FLAVOR_ZERO
                empty_flavor_block = None
            else:
                message = TITAN_LOG.sub("", line)
                body = FLAVOR_BODY.fullmatch(message)
                # _emit_block prefixes every line of captured child output with the flavor.
                if body and FLAVOR_EMPTY.fullmatch(TITAN_LOG.sub("", body[2])):
                    empty_flavor_block = body[1]
                    skip = body
                else:
                    skip = FLAVOR_SKIP.fullmatch(message) or FLAVOR_EMPTY.fullmatch(message)
                if not skip and integration:
                    skip = re.fullmatch(r"\[SKIPPED\] ([\w.-]+)", line)
                if skip and skip[1] not in skipped_flavors:
                    record = skip[1], "SKIPPED"
                    skipped_flavors.add(skip[1])
            pending = line if NODE_ONLY.fullmatch(line) else None
            location = f"{filename}:{n}"

            if record:
                node, status = record
                if status in {"ERROR", "FAILED"}:
                    recorded_failures.add(record)
                    if not first_failure:
                        first_failure = f"{location} {status} {_safe_node(node)}"
                if case is None or case in node:
                    counts[status] += 1
                    samples = examples.setdefault(status, [])
                    if len(samples) < 6:
                        samples.append(f"{location} {status} {_safe_node(node)}")
            if not first_failure:
                hook = re.fullmatch(r"- hook id: ([\w.-]+)", line)
                error = re.match(r"^E\s+([\w.]*(?:Error|Exception)):", line)
                diagnostic = re.fullmatch(r"ERROR .+ \[([a-z][a-z-]{1,55})\]", line)
                if hook and previous.endswith("Failed"):
                    first_failure = f"{location} pre-commit hook {hook[1]} 失败"
                elif error:
                    first_failure = f"{location} 异常类型 {error[1]}"
                elif diagnostic:
                    first_failure = f"{location} ERROR [{diagnostic[1]}]"
                elif line.startswith("::error::"):
                    first_failure = f"{location} Actions ::error::"
                elif integration and (match := re.fullmatch(r"\[(?:FAIL|FAILED)\] ([\w.-]+)", line)):
                    first_failure = f"{location} 配方入口报告失败 {match[1]}"
            if not counts and len(totals) < 2 and re.fullmatch(r"=+ [\d., a-z]+ in [\d.]+s(?: \([\d:]+\))? =+", line):
                summary = re.findall(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed)\b", line)
                if summary:
                    totals.append(f"{location} pytest 汇总 " + "，".join(f"{n} {s}" for n, s in summary))
            previous = line

    output = checkouts[:6]
    if not any("实际 checkout SHA" in row for row in output):
        output.append("未确认本仓实际 checkout SHA。")
    if first_failure:
        output.append(f"首个已识别的失败线索（整个 job） {first_failure}")
    if counts:
        output.append("具名结果记录 " + "，".join(f"{status} {count}" for status, count in counts.items()))
        ordered = [examples[s] for s in ("FAILED", "ERROR", "XPASS", "SKIPPED", "XFAIL", "PASSED", FLAVOR_ZERO) if s in examples]
        samples = ([group[0] for group in ordered] + [row for group in ordered for row in group[1:]])[:6]
        output.extend(samples)
        if sum(counts.values()) > len(samples):
            output.append(f"仅列 {len(samples)} 条，可按用例名筛选。")
    elif case is not None:
        output.append("未检出匹配用例的具名结果行。")
    else:
        output.append("未检出具名用例结果行。")
        output.extend(totals)
    return "\n".join(output)
