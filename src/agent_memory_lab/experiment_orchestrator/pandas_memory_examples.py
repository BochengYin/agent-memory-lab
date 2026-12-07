"""Source-only bounded code-example memory, separately from LLM experience cards.

Extraction never receives a future query. Whole small functions are retained;
oversized functions are skipped, never truncated. These are concrete repair
examples, not claims of abstract transfer or correctness in a future context.
"""
import ast
from dataclasses import replace
import hashlib
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import (
    BankSnapshot, MemoryCard, StoredCard, validate_card,
)


def declarations(text):
    result = {}
    def visit(body, parents=()):
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, (*parents, node.name))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                key = '.'.join((*parents, node.name))
                # An ambiguous repeated declaration is excluded, rather than chosen by position.
                result[key] = None if key in result else node
    visit(ast.parse(text).body)
    return result


def extract_examples(entry: Path, candidate: Path, source, *, repo, revision, token_count):
    cards, skipped = [], []
    for after in sorted((candidate / 'pandas/core').rglob('*.py')):
        path = after.relative_to(candidate).as_posix()
        before = entry / path
        if not before.is_file() or before.read_bytes() == after.read_bytes():
            continue
        old, new = declarations(before.read_text()), declarations(after.read_text())
        for name, node in sorted(new.items()):
            if node is None or name in old and old[name] is None:
                continue
            if name in old and ast.dump(old[name], include_attributes=False) == ast.dump(node, include_attributes=False):
                continue
            code = ast.unparse(node)
            stable = hashlib.sha256((source.source_task + '\0' + path + '\0' + name).encode()).hexdigest()[:16]
            card = MemoryCard(
                id='example-' + stable, repo=repo, upstream_revision=revision,
                paths=(path,), symbols=(name, path.removesuffix('.py').replace('/', '.') + '.' + name),
                trigger_keywords=('pandas', 'function', 'implementation'),
                preconditions=(f'Only if {name} is missing or unfinished; verify current signature, callers and imports.',),
                observed_failed_attempt=None,
                correction='Source-verified function example; adapt and test:\n```python\n' + code + '\n```',
                preserve=('Current behavior and dtype/index contracts.',),
                avoid=('Do not replace an already correct function or assume future applicability.',),
                sources=(source,),
            )
            try:
                size = validate_card(card, token_count)
            except ValueError:
                skipped.append({'path': path, 'symbol': name, 'reason': 'whole example exceeds 250 tokens'})
                continue
            cards.append(card)
    return tuple(cards), skipped


def example_banks(seed, update):
    """Append preserves all examples; maintenance deduplicates or quarantines scope conflicts."""
    seed_entries = tuple(StoredCard(c) for c in seed)
    appended = seed_entries + tuple(StoredCard(c) for c in update)
    groups = {}
    for entry in appended:
        key = (entry.card.repo, entry.card.upstream_revision, entry.card.paths, entry.card.symbols)
        groups.setdefault(key, []).append(entry)
    maintained, decisions = [], []
    for group in groups.values():
        variants = {g.card.correction for g in group}
        if len(variants) > 1:
            maintained.extend(replace(g, state='disputed', maintenance_status='scope_conflict') for g in group)
            decisions.append({'action': 'quarantine', 'ids': [g.card.id for g in group]})
        else:
            chosen = group[0]
            maintained.append(chosen)
            if len(group) > 1:
                decisions.append({'action': 'deduplicate_identical', 'ids': [g.card.id for g in group]})
    return {'none': BankSnapshot('none'), 'fixed': BankSnapshot('fixed', seed_entries),
            'append': BankSnapshot('append', appended), 'maintained': BankSnapshot('maintained', tuple(maintained))}, decisions
