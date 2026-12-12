"""Pure diagnostic planning."""
def plan(mode, validate_history=False, hours=1):
    if mode=='rapide': steps=['tests','qt','exe']
    elif mode in ('complet','regression'): steps=['tests','toolkit','qt','native','exe','benchmark','soak','endurance']
    elif mode=='performance': steps=['benchmark','endurance','exe']
    elif mode=='stress': steps=['tests','benchmark','soak','endurance']
    elif mode=='endurance': steps=['endurance']
    elif mode=='confidentialite': steps=['privacy']
    elif mode=='validation': steps=['copy'] if validate_history else []
    elif mode=='setup': steps=['build']
    elif mode=='kit':
        if validate_history: raise ValueError('Autotest ODK sans historique')
        steps=['odk_unit','toolkit']
    else: raise ValueError('Mode inconnu')
    if validate_history and mode not in ('setup','validation'): steps.append('copy')
    if mode=='validation' and not validate_history: raise ValueError('Consentement explicite requis')
    return steps


