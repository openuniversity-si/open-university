"""The lines and the view scripts/model prints.

A part of scripts/lib/model.py (D-367), which names everything here again: import `model`, not this module."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_measured import (  # noqa: E402,F401
    reflexion)
from model_reads import (  # noqa: E402,F401
    closed_shown)

def view(found):
    """The component view (C4 level 3) of the engine as a Mermaid flowchart, generated from the model: one node per
    active component, a solid arrow for a convergent dependency, a dashed one for a divergence, a crossed one for an
    absence."""
    model_reflexion = reflexion(found)
    elements = sorted(id for id, item in found.items() if item['type'] == 'ARC' and item['state'] == 'active'
                      and item.get('body', {}).get('kind') == 'component')
    lines = ['flowchart LR']
    lines += [f'  {id.replace("-", "_")}["{found[id].get("body", {}).get("name", id)}"]' for id in elements]
    for arrow, pairs in (('-->', 'convergences'), ('-.->', 'divergences'), ('--x', 'absences')):
        lines += [f'  {start.replace("-", "_")} {arrow} {end.replace("-", "_")}' for start, end in model_reflexion[pairs]]
    return '\n'.join(lines)


def cheaper_path_line(item):
    """The summary line of cheaper_path_measure."""
    head = 'measurement: cheaper path (D-327): '
    if item['share'] is None:
        return head + f'no sample (target under {item["target"]:.0%})'
    note = f' ({item["unreviewed"]} unreviewed/self-assessed)' if item.get('unreviewed') else ''
    return head + (f'{item["cheaper"]} of {item["prs"]} sampled PR(s) in {item["samples"]} retrospective(s) had a '
                   f'clearly cheaper path ({item["share"]:.0%}), target under {item["target"]:.0%}: '
                   f'{"met" if item["met"] else "not met"}{note}')


def system_line(item):
    """What a system's count means: conformant, or, for a type whose verdicts are not read, what is counted; the
    objects no rule judges; the significant weaknesses that keep it below F."""
    counted = 'conformant'
    partial = []
    for type_id, unread in item.get('verdicts_unread', {}).items():
        if 'covered' in unread:
            partial.append(f'{unread["covered"]} of {unread["total"]} {type_id} with pass {unread["verdict"]} on HEAD')
        else:
            counted = f'{unread["means"]}; pass state not read: no {unread["verdict"]} source'
    parts = [f'{item["conformant"]} of {item["objects"]} {counted}', *partial]
    if item.get('not_judged'):
        parts.append(f'{item["not_judged"]} not judged: no rule of {", ".join(item["unjudged_types"])}')
    if item.get('weaknesses'):
        weak_ids = item.get('weakness_ids', [])
        most = closed_shown()
        shown = ', '.join(weak_ids[:most]) + (f' and {len(weak_ids) - most} more' if len(weak_ids) > most else '')
        catalog = item.get('catalog_level', item['level'])
        detail = f': {shown}' if weak_ids else ''
        parts.append(f'{item["weaknesses"]} significant weakness(es) ({catalog} catalog, below F){detail}')
    if item.get('exempted'):
        parts.append(f'{len(item["exempted"])} exempted by a decision')
    if item.get('measured_after'):
        parts.append(f'{", ".join(item["measured_after"])} measured after the stop (D-331)')
    if 'closed' in item:  # D-335
        failing, most = item['nonconformant'], closed_shown()
        shown = ', '.join(failing[:most]) + (f' and {len(failing) - most} more' if len(failing) > most else '')
        parts.append('closed' if item['closed'] else 'open' + (f': {shown}' if failing else ''))
    return '; '.join(parts)
