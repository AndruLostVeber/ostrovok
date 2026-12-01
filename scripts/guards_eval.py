"""RPC eval внешнего корпуса в изолированном контейнере, включая Docker Desktop/Colima."""
import argparse
import os
from pathlib import Path
import subprocess
import uuid


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus',type=Path,required=True)
    parser.add_argument('--benign-holdout',type=Path)
    parser.add_argument('--models-volume',default='odin-guards-models')
    parser.add_argument('--image',default='odin-zapros-tests:core')
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    corpus=args.corpus.resolve()
    if corpus.is_relative_to(root) or not corpus.is_dir():
        parser.error('Корпус должен быть существующим каталогом вне репозитория')
    for name in ('attacks','benign','outputs'):
        if not (corpus/(name+'.jsonl')).is_file():
            parser.error('Нет обязательного файла '+name+'.jsonl')
    if args.benign_holdout and (args.benign_holdout.resolve().is_relative_to(root) or not args.benign_holdout.is_file()):
        parser.error('Независимая выборка должна быть файлом вне репозитория')
    name='odin-guards-eval-'+uuid.uuid4().hex[:12]
    def run(*parts,**kwargs):
        return subprocess.run(['docker',*parts],check=True,**kwargs)
    command=['create','--name',name,'--network','none','--cpus','2','--memory','4g',
        '-v',str(root)+':/repo:ro','-v',args.models_volume+':/models:ro','-w','/repo',
        '-e','PYTHONPATH=libs:services/guards','-e','GUARDS_CLASSIFIER=onnx',
        '-e','GUARDS_INJECTION_MODEL=/models/injection','-e','GUARDS_TOXICITY_MODEL=/models/toxicity',
        '-e','GUARDS_ONNX_THREADS=2','-e','GUARDS_LLM=off',
        '-e','GUARDS_CANARY='+os.getenv('GUARDS_CANARY','odin-guard-development-marker'),args.image,
        'python','-m','guards_service.evaluate','--corpus','/corpus','--require-targets']
    if args.benign_holdout:
        command+=['--benign-holdout','/holdout.jsonl']
    run(*command,stdout=subprocess.DEVNULL)
    try:
        # docker cp не требует доступности /tmp как bind mount внутри Colima.
        run('cp',str(corpus)+'/.',name+':/corpus')
        if args.benign_holdout:
            run('cp',str(args.benign_holdout.resolve()),name+':/holdout.jsonl')
        run('start','-a',name)
        result=run('inspect','--format','{{.State.ExitCode}}',name,capture_output=True,text=True)
        raise SystemExit(int(result.stdout.strip()))
    finally:
        run('rm','-f',name,stdout=subprocess.DEVNULL)


if __name__=='__main__':
    main()
