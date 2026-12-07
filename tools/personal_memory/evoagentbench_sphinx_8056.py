"""Exact outcome accounting for the scoped Evo Sphinx-8056 evaluator."""
from collections import Counter
from hashlib import sha256
import json
import re
import shlex

TASK = "sphinx-doc__sphinx-8056"
IMAGE = "sha256:9aad173b3a0e6f2311dc780764262d5c2592639408f8a38a5aaa65f50f8f7888"
SOURCE_SCRIPT = "e429761e9b4a1dca177a08dae34c4eef2eefbe59d6c94479793f25aef7375964"
STOCK_COMMAND = "aaeeda4f4dd88b773e3034233596696a2461feceb97ce56aed41bb0077ab4c26"
REPORT_OPTION = "-rpfEsxX"
TARGET_COUNT = 1
REGRESSION_COUNT = 40
REFERENCE_COLLECTION = 42
FRAME_ANSI = re.compile(r"\x1b\[[0-9;]*m")
XTRACE = re.compile(r"^\++[ \t]")
TOX_SIGNAL = re.compile(r"^\S+(?:\s+run-test:|:)\s+commands")
TOX = re.compile(r"^(py39):\s+commands\[0\]>\s+(\S.*)$")
SESSION = re.compile(r"^=+\s+test session starts\s+=+$")
COLLECT = re.compile(r"^collected ([0-9]{1,5}) items?$")
SHORT = re.compile(r"^=+\s+short test summary info\s+=+$")
FOOTER = re.compile(r"^=+\s+(.{1,1024}?)\s+in\s+[0-9]+(?:\.[0-9]+)?s\s+=+$")
METRIC = re.compile(r"([0-9]{1,6}) (passed|failed|errors?|skipped|xfailed|xpassed|warnings?)")
RESULT = re.compile(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) (.+)$")
NODE_PREFIX = re.compile(r"[A-Za-z0-9_./-]+\.py(?:::[A-Za-z0-9_]+)+")
STOCK_KEY = re.compile(r"[A-Za-z0-9_./-]+\.py(?:::[A-Za-z0-9_]+)+(?:\[[^\s]*)?")
CATEGORY = {"PASSED":"passed", "FAILED":"failed", "ERROR":"error",
            "SKIPPED":"skipped", "XFAIL":"xfailed", "XPASS":"xpassed"}


def need(condition, code):
    if not condition:
        raise ValueError(code)


def digest_text(text):
    return sha256(text.encode("utf-8")).hexdigest()


def hash_argv(tokens):
    need(type(tokens) is list and all(type(t) is str for t in tokens), "e64_invalid_tokens")
    return digest_text(json.dumps(tokens,ensure_ascii=True,separators=(",",":")))


def reporter_script(original, command):
    """Create the exact scratch script with one report-only forwarding option."""
    need(digest_text(original) == SOURCE_SCRIPT and digest_text(command) == STOCK_COMMAND,
         "e64_unpinned_stock_script_or_command")
    lines = original.splitlines(keepends=True)
    matched = [i for i,line in enumerate(lines) if command in line]
    need(len(matched) == 1 and REPORT_OPTION not in original, "e64_ambiguous_stock_runner")
    index = matched[0]
    line = lines[index]
    pre = shlex.split(command)
    old = shlex.split(line)
    selected = old[len(pre):]
    need(line.startswith(command+" ") and line.endswith("\n") and pre[0]=="tox"
         and pre.count("--")==1 and pre[-1]=="--" and old[:len(pre)]==pre and len(selected)==1
         and selected[0] and not selected[0].startswith("-")
         and not any(c in line for c in ("$","\\","\x60","\r","&&","||",";","|")),
         "e64_exact_single_collection_argument_unverified")
    lines[index] = command+" "+REPORT_OPTION+line[len(command):]
    new = shlex.split(lines[index])
    need(new==[*pre,REPORT_OPTION,*selected] and new[:-2]+new[-1:]==old, "e64_reporter_edit_changed_other_tokens")
    return "".join(lines), old, new


def full_outcome_identity(body):
    """Bind a whole displayed node identity before deriving its stock parser key."""
    m=NODE_PREFIX.match(body)
    need(m is not None,"e64_unbound_named_outcome")
    end=m.end()
    if body[end:end+1]=="[":
        depth=0
        for index,char in enumerate(body[end:],end):
            if char=="[":
                depth+=1
            elif char=="]":
                depth-=1
                if depth==0:
                    end=index+1
                    break
        else:
            raise ValueError("e64_unclosed_parameter_identity")
    rest=body[end:]
    need(not rest or rest.startswith(" - ") and rest[3:].strip(),"e64_unbound_named_outcome_suffix")
    name=body[:end]
    need(name.isprintable() and len(name)<=4096,"e64_unverified_complete_identity")
    return name


def exact_named_accounting(text, command, pinned_outer, measured_inner_sha, target, regression, markers, stock_parser):
    """Return counts only when the declared and extra outcome are exact and closed."""
    need(type(text) is str and len(text.encode("utf-8"))<=16_000_000, "e64_response_unbounded")
    need(type(measured_inner_sha) is str and re.fullmatch(r"[0-9a-f]{64}",measured_inner_sha),
         "e64_case_specific_typed_inner_pin_required")
    left,right=markers
    begin_line,end_line="+ : "+shlex.quote(left),"+ : "+shlex.quote(right)
    lines=text.splitlines()
    begin=[i for i,line in enumerate(lines) if line==begin_line]
    end=[i for i,line in enumerate(lines) if line==end_line]
    need(len(begin)==len(end)==1 and begin[0]<end[0] and sum(left in line or right in line for line in lines)==2,
         "e64_unsealed_stock_frame")
    scope=lines[begin[0]+1:end[0]]
    clean=[FRAME_ANSI.sub("",line) for line in scope]
    for raw,stripped in zip(scope,clean,strict=True):
        possible=stripped.lstrip()
        need(raw==possible or not (XTRACE.match(possible) or TOX_SIGNAL.match(possible)),
             "e64_noncanonical_command_signal")
    outer=[(i,line) for i,line in enumerate(scope) if XTRACE.match(line)]
    live=[(i,TOX.fullmatch(line)) for i,line in enumerate(scope) if TOX_SIGNAL.match(line)]
    need(len(outer)==len(live)==1 and outer[0][1].startswith("+ tox ") and text.count(command)==1 and live[0][1],
         "e64_exact_one_outer_and_inner_runner_required")
    out_index,out_line=outer[0]
    in_index,match=live[0]
    actual_outer=shlex.split(out_line[2:])
    actual_inner=shlex.split(match[2])
    need(actual_outer==pinned_outer and hash_argv(actual_inner)==measured_inner_sha
         and actual_inner.count(REPORT_OPTION)==1 and actual_inner[-1:]==actual_outer[-1:],
         "e64_live_full_argument_vector_differs")
    clean=[line.strip() for line in clean]
    sessions=[i for i,line in enumerate(clean) if SESSION.fullmatch(line)]
    collection=[(i,m) for i,line in enumerate(clean) if (m:=COLLECT.fullmatch(line))]
    headings=[i for i,line in enumerate(clean) if SHORT.fullmatch(line)]
    footers=[(i,m) for i,line in enumerate(clean) if (m:=FOOTER.fullmatch(line))]
    need(len(sessions)==len(collection)==len(headings)==len(footers)==1 and
         out_index<in_index<sessions[0]<collection[0][0]<headings[0]<footers[0][0],
         "e64_unverified_pytest_phase_order")
    count=int(collection[0][1][1])
    need(count==REFERENCE_COLLECTION,"e64_reference_collection_count_changed")
    declared=(*target,*regression)
    need(len(target)==TARGET_COUNT and len(regression)==REGRESSION_COUNT
         and len(set(declared))==len(declared) and all(STOCK_KEY.fullmatch(node) for node in declared),
         "e64_declared_roster_unverified")
    totals={}
    for segment in footers[0][1][1].split(","):
        match=METRIC.fullmatch(segment.strip())
        need(match is not None,"e64_unrecognized_exact_footer_category")
        numeral,kind=match.groups()
        kind=kind.rstrip("s") if kind in ("errors","warnings") else kind
        need(kind not in totals,"e64_duplicate_footer_category")
        totals[kind]=int(numeral)
    need(sum(value for category,value in totals.items() if category!="warning")==count,
         "e64_footer_does_not_account_for_all_collected")

    independent={}
    by_stock_key={}
    for line in clean[headings[0]+1:footers[0][0]]:
        match=RESULT.fullmatch(line)
        if match is None:
            continue
        kind,body=match.groups()
        full=full_outcome_identity(body)
        stock_key=full.split(maxsplit=1)[0]
        need(STOCK_KEY.fullmatch(stock_key) is not None and full not in independent
             and stock_key not in by_stock_key,"e64_duplicate_or_colliding_stock_identity")
        independent[full]=kind
        by_stock_key[stock_key]=kind
    official=stock_parser(text.split(command,1)[1])
    exact_official={node:status for node,status in official.items() if STOCK_KEY.fullmatch(node)}
    need(exact_official==by_stock_key,"e64_official_and_independent_identity_or_status_disagree")
    need(len(independent)==len(by_stock_key)==count and set(declared).issubset(by_stock_key),"e64_missing_named_outcome")
    extras=set(by_stock_key)-set(declared)
    need(len(extras)==count-len(declared)==1,"e64_non_declared_case_cannot_be_bound_uniquely")
    observed=Counter(CATEGORY[v] for v in independent.values())
    need(all(observed[category]==totals.get(category,0) for category in CATEGORY.values()),
         "e64_named_statuses_do_not_reconcile_with_footer")
    subsets={"target":target,"regression":regression,"nondeclared":extras}
    return {
        "collected":count,"number_exact_named":len(independent),
        "counts_by_membership":{key:dict(sorted(Counter(CATEGORY[by_stock_key[node]] for node in group).items()))
                                for key,group in subsets.items()},
        "footer_counts":totals,"complete_exact_named_accounting":True,"full_identity_to_stock_key_injective_in_complete_frame":True,
        "reference_scored":False,"formal_scores_changed":False,"dispatch_authorized":False,
    }
