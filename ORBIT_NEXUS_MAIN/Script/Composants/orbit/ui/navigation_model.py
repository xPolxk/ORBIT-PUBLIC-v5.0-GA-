"""Pure navigation ordering; no Qt and no persistent side effects."""
ORDER_KEY = 'workspace/tab_order_v1'
SECONDARY = frozenset({'web','games','media','references','calendar'})
DEFAULT_HIDDEN = frozenset({'files','web','games','media'})

def nav_group(key):
    return 'secondary' if key in SECONDARY else 'primary'

def grouped_order(order):
    # Archives remain last in the primary group, even after drag & drop.
    return ([k for k in order if nav_group(k)=='primary' and k!='archive']
            + (['archive'] if 'archive' in order else [])
            + [k for k in order if nav_group(k)=='secondary'])



def normalized_order(raw, keys):
    keys = list(keys)
    if not isinstance(raw, str) or not raw:
        return keys
    parts = raw.split(',')
    if len(parts) != len(set(parts)) or any(not p for p in parts):
        return keys
    return [p for p in parts if p in keys] + [k for k in keys if k not in parts]


def moved_order(order, hidden, source, target):
    """Move within visible slots; hidden keys are not lost or moved."""
    order = list(order)
    visible = [k for k in order if k not in hidden]
    if source not in visible or target not in visible or source == target:
        return order
    index = visible.index(target)
    visible.remove(source)
    visible.insert(index, source)
    iterator = iter(visible)
    return [k if k in hidden else next(iterator) for k in order]


def sidebar_label(label, key):
    # The archive anchor is intentionally not presented as draggable.
    return ('    ' if key == 'archive' else '⠿  ') + label



def sidebar_tooltip(label, key, collapsed):
    if key == 'settings':
        return label + ' · Navigation personnalisable : afficher les onglets masqués (Internet, Fichiers…).'
    if collapsed or key == 'archive':
        return label
    return label + ' · Alt+↑/↓ ou glisser pour déplacer'
