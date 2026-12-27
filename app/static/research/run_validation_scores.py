"""Score a frozen pilot, validation or main study ZIP on both Ollama models in this runtime."""
import argparse
import base64
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import requests
from jsonschema import ValidationError, validate


HOST = 'http://127.0.0.1:11434'


def digest(content):
    return hashlib.sha256(content).hexdigest()


def identities(models):
    tags = requests.get(HOST + '/api/tags', timeout=15)
    tags.raise_for_status()
    runtime = requests.get(HOST + '/api/version', timeout=15)
    runtime.raise_for_status()
    by_name = {tag['name']: tag['digest'] for tag in tags.json()['models']}
    if missing := set(models) - by_name.keys():
        raise ValueError(f'Pull the required model tags first: {sorted(missing)}')
    return {model: {'digest': by_name[model], 'runtime': runtime.json()['version']} for model in models}


def evaluate(model, prompt, image, manifest):
    for attempt in range(2):
        try:
            response = requests.post(HOST + '/api/generate', timeout=(10, 360), json={
                'model': model, 'prompt': prompt, 'images': [image], 'stream': False,
                'format': manifest['schema'], 'options': manifest['options'],
            })
            response.raise_for_status()
            body = response.json()
            if body.get('done_reason') == 'length':
                raise ValueError('The model reached the response length limit.')
            score = json.loads(body['response'])
            validate(score, manifest['schema'])
            return score
        except (requests.ConnectionError, requests.Timeout):
            if attempt:
                raise
            time.sleep(2)


def run(bundle, output, *, repeat=None, expected_identity=None):
    with ZipFile(bundle) as archive:
        raw = archive.read('validation-manifest.json')
        manifest = json.loads(raw)
        if manifest.get('version') != 1:
            raise ValueError('Unsupported validation bundle.')
        if repeat is not None and manifest.get('dataset_split') != 'pilot':
            raise ValueError('Use a pilot bundle for test/retest.')
        models = manifest['models']
        identity = dict(version=1, cohort_id=digest(raw), identities=identities(models))
        if expected_identity is not None and identity != expected_identity:
            raise ValueError('The ZIP, model digest or Ollama version changed between passes.')
        document = {**identity, 'predictions': {model: {} for model in models}, 'errors': {}}
        if output.exists():
            saved = json.loads(output.read_text(encoding='utf-8'))
            if any(saved.get(key) != value for key, value in identity.items()):
                raise ValueError('The ZIP or model identity changed. Choose a new output filename.')
            if saved.get('identity_check', 'verified') not in ('pending', 'verified'):
                raise ValueError('Invalidated checkpoint. Choose a new output filename.')
            previous = saved.get('retest', {})
            if previous.get('pass') != repeat:
                raise ValueError('Checkpoint belongs to a different pass. Choose a new output location.')
            if repeat is not None:
                if previous.get('status') == 'finished':
                    print(f'Pass {repeat} already finished. Keeping the original results.', flush=True)
                    return saved
                if previous.get('status') != 'running':
                    raise ValueError('Invalidated checkpoint. Use a fresh directory.')
            document = saved
            if repeat is None and 'identity_check' not in saved and any(saved['predictions'].values()):
                document['resumed_legacy'] = True
        elif repeat is not None:
            document['retest'] = {'pass': repeat, 'run_id': uuid4().hex, 'status': 'running',
                                  'started_at': datetime.now(timezone.utc).isoformat()}
        if repeat is None:
            # The last generated score may be saved before the final identity request succeeds.
            document['identity_check'] = 'pending'

        def save():
            pending = output.with_suffix('.tmp')
            pending.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
            pending.replace(output)

        for model in models:
            for view in manifest['images']:
                iid = view['image_id']
                content = archive.read(view['path'])
                if digest(content) != view['sha256']:
                    raise ValueError(f'Image checksum mismatch: {iid}')
                image = base64.b64encode(content).decode('ascii')
                predictions = document['predictions'][model].setdefault(iid, {})
                for level, prompt in manifest['prompts'].items():
                    if level in predictions:
                        continue
                    key = f'{model}/{iid}/{level}'
                    print(key, flush=True)
                    started = time.monotonic()
                    try:
                        predictions[level] = evaluate(model, prompt, image, manifest)
                    except (requests.ConnectionError, requests.Timeout) as error:
                        document['errors'][key] = type(error).__name__
                        save()
                        raise
                    except (requests.RequestException, ValueError, KeyError, ValidationError) as error:
                        document['errors'][key] = error.message if isinstance(error, ValidationError) else str(error)
                    else:
                        document.setdefault('elapsed_seconds', {})[key] = round(time.monotonic() - started, 4)
                        document['errors'].pop(key, None)
                    save()
        if identities(models) != identity['identities']:
            if repeat is not None:
                document['retest']['status'] = 'invalid'
            else:
                document['identity_check'] = 'invalid'
            save()
            raise ValueError('The models changed during scoring. Treat this checkpoint as invalid.')
        if repeat is not None:
            document['retest'].update(status='finished', finished_at=datetime.now(timezone.utc).isoformat())
        else:
            document['identity_check'] = 'verified'
        save()
        completed = sum(len(levels) for images in document['predictions'].values() for levels in images.values())
        print(f'{completed}/{len(models) * len(manifest["images"]) * len(manifest["prompts"])} scores saved; '
              f'{len(document["errors"])} errors.', flush=True)
        return document


def run_repeats(bundle, directory, count):
    """Keep a separate resumable checkpoint for each fixed-settings pass."""
    if count < 2:
        raise ValueError('Test/retest requires at least two passes.')
    directory.mkdir(parents=True, exist_ok=True)
    identity = None
    for number in range(1, count + 1):
        print(f'Pass {number}/{count}', flush=True)
        document = run(bundle, directory / f'run-{number:02d}.json', repeat=number, expected_identity=identity)
        identity = {key: document[key] for key in ('version', 'cohort_id', 'identities')}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('--output', type=Path, help='Single score file, or a directory with --repeats.')
    parser.add_argument('--repeats', type=int, help='Run N independent pilot passes with frozen settings.')
    args = parser.parse_args()
    if args.repeats is None:
        run(args.bundle, args.output or Path('validation-scores.json'))
    elif not args.output or args.repeats < 2:
        parser.error('--repeats requires N >= 2 and --output DIRECTORY')
    else:
        run_repeats(args.bundle, args.output, args.repeats)
