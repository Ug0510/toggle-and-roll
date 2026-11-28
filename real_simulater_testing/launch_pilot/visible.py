"""Render only fields or choices available in the frozen participant interface."""
from html.parser import HTMLParser



class Reasons(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.in_option = None
        self.rows = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'select':
            self.active = values.get('id') == 'reason'
        if tag == 'option' and self.active:
            self.in_option = values.get('value')

    def handle_data(self, data):
        if self.active and self.in_option:
            self.rows[self.in_option] = data.strip()

    def handle_endtag(self, tag):
        if tag == 'select':
            self.active = False
        if tag == 'option':
            self.in_option = None


def reason_options(root):
    parser = Reasons()
    parser.feed((root / 'layer4/static/index.html').read_text())
    if not parser.rows:
        raise ValueError('Hold reasons unavailable.')
    return parser.rows


def projection(view, privacy, reasons):
    screens = []
    for ticket in view['tickets']:
        if not ticket['available']:
            continue
        outcome = ticket.get('outcome') or {}
        if outcome.get('terminal'):
            continue
        number = ticket['id']
        if ticket.get('applying') or ticket.get('rechecking'):
            screens.append({'ticket': number, 'status': 'Working. The form is locked.'})
            continue
        if outcome.get('status') == 'verification_pending':
            row = {'ticket': number, 'status': 'Apply recorded. Verification pending.',
                   'actions': ['Recheck'] if ticket.get('verification_retry') else []}
            messages = {
                'cli_timeout': 'The Flagsmith CLI timed out during verification.',
                'one_sided_sample': 'The signed-in sample showed a single checkout experience.',
                'sdk_unavailable': 'The checkout SDK did not return enough data to verify behavior.',
                'readback_unavailable': 'The verifier could not read the saved rollout configuration.',
            }
            detail = messages.get((outcome.get('diagnostic') or {}).get('code'))
            if detail:
                row['detail'] = detail
            screens.append(row)
            continue
        ev = ticket['evidence']
        # Exact DOM fields from static/app.js renderTicket/renderOverrides and the skill picker.
        row = {'ticket': number,
               'status': (outcome.get('skill_order_feedback') or 'The action did not complete. Review this ticket and try again.') if outcome else 'Open',
               'feature': ev['feature'], 'environment': ev['environment'],
               'flag_default': 'Enabled' if ev['flag_default_enabled'] else 'Disabled',
               'repository_summary': ev['repo_summary'], 'repository_source': ev.get('repo_source'),
               'override_rows': [{k: x.get(k) for k in ('id', 'name', 'enabled', 'priority','rule','precedence_review')}
                                 for x in ev['overrides']],
               'ordered_skills': [], 'actions': ['Apply', 'Hold'], 'hold_reasons': reasons}
        if ticket.get('proposal') and view['arm'] == 'assisted':
            row['ordered_skills'] = [s['skill_id'] for s in ticket['proposal']['steps']]
            row['suggested_reasons'] = [s['reason'] for s in ticket['proposal']['steps']]
            hold = ticket['proposal'].get('hold')
            if hold:
                row['suggested_action'] = 'Hold'
                row['suggested_hold'] = {'reason': hold['reason_code'], 'override_id': (hold['override_ids'] or [None])[0],
                                         'why': hold['reason'], 'question': hold['question']}
            elif row['ordered_skills']:
                row['suggested_action'] = 'Apply'
        screens.append(row)
    return privacy.project({'request': view['task'], 'remaining_seconds': view['seconds_remaining'],
                            'catalog': view['catalog'], 'tickets': screens})


def payload(choice, page, view):
    action = choice.get('action')
    if action in ('Finish','Wait'):
        return None
    ticket = next((t for t in page['tickets'] if t['ticket'] == choice.get('ticket')), None)
    if ticket is None or action not in ticket.get('actions', []):
        raise ValueError('The selected ticket or action is unavailable.')
    result = {'ticket': ticket['ticket'], 'action': action.lower()}
    if action == 'Recheck':
        matching = next(t for t in view['tickets'] if t['id'] == ticket['ticket'])
        return {**result, 'attempt': matching['verification_retry']['attempt']}
    skills = choice.get('skills')
    if not isinstance(skills, list) or len(skills) != len(set(skills)) or any(
            s not in {item['id'] for item in page['catalog']} for s in skills):
        raise ValueError('Select an ordered list of available skills.')
    result['skills'] = skills
    if action == 'Hold':
        if choice.get('reason') not in ticket['hold_reasons']:
            raise ValueError('Select a displayed hold reason.')
        override = choice.get('override_id')
        ids = [x['id'] for x in ticket['override_rows']]
        if (ids and override not in ids) or (not ids and override is not None):
            raise ValueError('Select a displayed override row if one is present.')
        result.update(reason=choice['reason'], override_id=override)
    return result
