"""Score the fixed pilot or validation ZIP on both Ollama models in this runtime."""
import argparse
import base64
import hashlib
import json
import time
from uuid import uuid4
from pathlib import Path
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


def run(bundle, output):
    with ZipFile(bundle) as archive:
        raw = archive.read('validation-manifest.json')
        manifest = json.loads(raw)
        if manifest.get('version') != 1:
            raise ValueError('Unsupported validation bundle.')
        models = manifest['models']
        identity = dict(version=1, cohort_id=digest(raw), identities=identities(models))
        document = {**identity, 'run_id': uuid4().hex, 'seconds': {}, 'predictions': {model: {} for model in models}, 'errors': {}}
        if output.exists():
            saved = json.loads(output.read_text(encoding='utf-8'))
            if any(saved.get(key) != value for key, value in identity.items()):
                raise ValueError('The ZIP or model identity changed. Choose a new output filename.')
            document = saved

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
                    try:
                        started = time.perf_counter()
                        predictions[level] = evaluate(model, prompt, image, manifest)
                        document.setdefault('seconds', {})[key] = round(time.perf_counter()-started, 3)
                    except (requests.ConnectionError, requests.Timeout) as error:
                        document['errors'][key] = type(error).__name__
                        save()
                        raise
                    except (requests.RequestException, ValueError, KeyError, ValidationError) as error:
                        document['errors'][key] = error.message if isinstance(error, ValidationError) else str(error)
                    else:
                        document['errors'].pop(key, None)
                    save()
        if identities(models) != identity['identities']:
            raise ValueError('The models changed during scoring. Treat this checkpoint as invalid.')
        completed = sum(len(levels) for images in document['predictions'].values() for levels in images.values())
        print(f'{completed}/{len(models) * len(manifest["images"]) * len(manifest["prompts"])} scores saved; '
              f'{len(document["errors"])} errors.', flush=True)
        return document


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('--output', type=Path, default=Path('validation-scores.json'))
    parser.add_argument('--repeats', type=int, choices=(1,2,3), default=1)
    args = parser.parse_args()
    for repeat in range(1, args.repeats + 1):
        path = args.output if repeat == 1 else args.output.with_name(f'{args.output.stem}-run{repeat}.json')
        run(args.bundle, path)
