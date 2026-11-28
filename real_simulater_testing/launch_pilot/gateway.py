"""Ephemeral subscription model gateway. Backend stores the trace; gateway keeps only usage in RAM."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SETUP = Path(os.environ.get('TOGGLE_ROLL_PILOT_SETUP') or Path(__file__).with_name('protocol.json'))
P = json.loads(SETUP.read_bytes())
INSTRUCTIONS = """You are operating a release interface as the developer described in the profile.
Use only the supplied screen, your previous actions in this session and the request on the screen. Choose an action yourself. You may revise the displayed skill order. Select the skills by their exact IDs in the order you want.
Reply only with one JSON object containing action, ticket, skills, reason and override_id. Use the displayed action name exactly. For a hold, use a displayed reason key and select an override ID when a row is present. For fields not applicable to an action use an empty array, empty string or null. Wait is available, and Finish ends your session."""
DISABLED = ('shell_tool','unified_exec','multi_agent','apps','plugins','computer_use','browser_use','image_generation',
            'memories','skill_search','sleep_tool','request_permissions_tool','standalone_web_search')
FIELDS = ('input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens')


def call(work, request, cfg):
    # Only filesystem reads needed for CLI/auth and its empty workdir remain available. Disable host skill and history access.
    home = Path.home()
    denied = [home / item for item in (
        'Desktop', '.ssh', '.agents', '.config', '.codex/attachments', '.codex/sessions',
        '.codex/archived_sessions', '.codex/memories', '.codex/AGENTS.md', '.codex/history.jsonl',
    )]
    rule = '(version 1)(allow default)'
    for path in denied:
        rule += '(deny file-read* file-write* (subpath ' + json.dumps(str(path)) + '))'
    cmd=['/usr/bin/sandbox-exec','-p',rule,shutil.which('codex'),'exec','--json','--ephemeral','--ignore-user-config',
         '--ignore-rules','--sandbox','read-only','--skip-git-repo-check','--cd',str(work),'--model',P['model']]
    for feat in DISABLED:cmd+=['--disable',feat]
    cmd+=['--enable','skip_host_skill_discovery']
    for opt in ('web_search="disabled"','history.persistence="none"','approval_policy="never"','project_doc_max_bytes=0',
                'model_reasoning_effort='+json.dumps(P['reasoning_effort']),'allow_login_shell=false',
                'log_dir='+json.dumps(str(work/'logs')),'sqlite_home='+json.dumps(str(work/'sqlite')),
                'model_instructions_file='+json.dumps(str(cfg))):
        cmd+=['-c',opt]
    cmd+=['-']
    env={k:os.environ[k] for k in ('PATH','HOME','USER','LANG','LC_ALL','TERM','SHELL','TMPDIR') if k in os.environ}
    env.update(RUST_LOG='off',OTEL_SDK_DISABLED='true',TMPDIR=str(work/'tmp'))
    proc=subprocess.run(cmd,cwd=work,env=env,input=json.dumps(request),capture_output=True,text=True,timeout=P['model_call_timeout_seconds'])
    if proc.returncode:
        # Avoid echoing raw prompts and values from diagnostics.
        return {'status':'gateway_failed','error_code':proc.returncode,
                'diagnostic_class':'auth' if 'auth' in proc.stderr.lower() else 'runtime'}
    usage=None;answer=None
    for line in proc.stdout.splitlines():
        row=json.loads(line)
        item=row.get('item') or {}
        if item.get('type') in ('command_execution','mcp_tool_call','web_search','file_change','collab_tool_call'):
            return {'status':'gateway_failed','diagnostic_class':'unexpected_tool'}
        if item.get('type')=='agent_message':
            raw=item['text'].strip()
            if raw.startswith('```'):
                raw=raw.split('\n',1)[1].rsplit('```',1)[0].strip()
            try:answer=json.loads(raw)
            except ValueError:answer={'action':'Invalid'}
        if row.get('type')=='turn.completed':usage=row['usage']
    if not isinstance(answer,dict) or not isinstance(usage,dict):
        return {'status':'gateway_failed','diagnostic_class':'missing_answer_or_usage'}
    return {'status':'ok','answer':answer,'usage':{f:usage.get(f,0) for f in FIELDS}}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--volatile-dir',required=True,type=Path,help='Existing RAM disk, separate from project and home')
    parser.add_argument('--calibrate',action='store_true')
    parser.add_argument('--summary',type=Path,help='Optional shareable aggregate report destination (never includes model traces)')
    parser.add_argument('ssh',nargs=argparse.REMAINDER)
    args=parser.parse_args()
    with TemporaryDirectory(dir=args.volatile_dir) as scratch:
        work=Path(scratch)
        for n in ('tmp','sqlite','logs'):(work/n).mkdir(mode=0o700)
        cfg=work/'instructions.txt';cfg.write_text(INSTRUCTIONS)
        if args.calibrate:
            result=call(work,{'profile':'A new participant.','screen':{'request':'Submit the option named Teal as the ticket, using the displayed action.',
                              'options':['Amber','Teal'],'actions':['Submit']},'previous_actions':[]},cfg)
            print(json.dumps(result));return 0 if result['status']=='ok' and 'Teal' in json.dumps(result['answer']) else 1
        argv=args.ssh[1:] if args.ssh and args.ssh[0]=='--' else args.ssh
        if not argv:parser.error('Pass backend ssh command after --')
        backend=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,bufsize=1)
        try:
            for line in backend.stdout:
                event=json.loads(line)
                if event['event']=='decision':
                    try:
                        result=call(work,event['request'],cfg)
                    except (OSError,ValueError,subprocess.SubprocessError):
                        result={'status':'gateway_failed','diagnostic_class':'runtime'}
                    backend.stdin.write(json.dumps(result)+'\n');backend.stdin.flush()
                    print(event['participant'],result['status'],result.get('usage',{}),flush=True)
                elif event['event']=='summary':
                    if args.summary:
                        args.summary.write_text(json.dumps(event['report'],indent=2)+'\n')
                    print('Final dashboard:',event['report'].get('native'),flush=True)
                else:
                    print({k:v for k,v in event.items() if k in ('event','experiment_id','session','arm','ticket','action','state')},flush=True)
        finally:
            backend.stdin.close()
        return backend.wait()


if __name__=='__main__':
    sys.exit(main())
