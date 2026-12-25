"""Describe each reviewed sample point at three prompt levels using Ollama."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import time
from zipfile import ZipFile

import requests


LEVELS = ('BASE', 'GUIDED', 'EXPERT')
OLLAMA_URL = 'http://127.0.0.1:11434'
OPTIONS = {'seed': 42, 'temperature': 0, 'num_ctx': 8192, 'num_predict': 2048, 'repeat_penalty': 1.12}
RETRY_TOKENS = 4096
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
DESCRIPTION_PROTOCOL = 7
DESCRIPTION_RULES = (
    'در JSON فقط چهار فیلد بده. در physical_fa وضع کالبدی و در visual_fa کیفیت بصری همان مسیر را به فارسی بنویس. '
    'اگر یک بخش قابل تشخیص نیست، در همان بخش «قابل تشخیص نیست» بنویس. '
    'در unjudgeable_fa بگو چه چیزی به چه علت قابل بررسی نیست. اگر محدودیتی نداری این رشته را خالی بگذار. '
    'در evidence_refs فقط کد عکس‌های مرتبط را قرار بده. این کدها را در متن ننویس. '
    'اگر هیچ نمایی پیاده‌رو را نشان نمی‌دهد، هر دو بخش را غیرقابل تشخیص اعلام کن، علت را حتماً در unjudgeable_fa بنویس و evidence_refs را خالی بگذار.'
)
RETRY_INSTRUCTIONS = (
    'هر دو بخش فارسی را کامل کن. اگر کد عکسی ثبت نمی‌کنی، درج علت در unjudgeable_fa الزامی است. JSON را ببند.'
)

PERSIAN_LETTERS = re.compile(r'[\u0621-\u064a\u067e\u0686\u0698\u06a9\u06af\u06cc]')
LATIN_LETTERS = re.compile(r'[A-Za-z]')


class ModelResponseError(ValueError):
    def __init__(self, message, raw_response):
        super().__init__(message)
        self.raw_response = raw_response


def digest(content):
    return hashlib.sha256(content).hexdigest()


def model_identity(model):
    tags = requests.get(OLLAMA_URL + '/api/tags', timeout=10)
    tags.raise_for_status()
    installed = next((item for item in tags.json()['models'] if item['name'] == model), None)
    if installed is None:
        raise ValueError(f'Model {model} is not installed in this Ollama runtime.')
    version = requests.get(OLLAMA_URL + '/api/version', timeout=10)
    version.raise_for_status()
    return {'name': model, 'digest': installed['digest'], 'ollama_version': version.json()['version']}


def describe(point, prompt, rules, context, refs, images, model, options=OPTIONS, retry=False):
    schema = {
        'type': 'object',
        'properties': {
            'physical_fa': {'type': 'string', 'minLength': 1},
            'visual_fa': {'type': 'string', 'minLength': 1},
            'evidence_refs': {'type': 'array', 'maxItems': len(refs), 'items': {'type': 'string', 'enum': list(refs)}},
            'unjudgeable_fa': {'type': 'string'},
        },
        'required': ['physical_fa', 'visual_fa', 'evidence_refs', 'unjudgeable_fa'],
        'additionalProperties': False,
    }
    views = '\n'.join(context['view'].format(
        ref=ref, heading=view['azimuth_heading'],
        direction=context.get('directions', {}).get(format(view['azimuth_heading'], 'g'), ''),
    ) for ref, view in refs.items())
    target = point['target_sidewalk'] or context['default_target']
    instructions = context['instructions'].format(target=target, views=views)
    if retry:
        instructions += f'\n\n{RETRY_INSTRUCTIONS}'
    response = requests.post(OLLAMA_URL + '/api/generate', json={
        'model': model, 'stream': False, 'keep_alive': '2m', 'format': schema, 'images': images,
        'options': options,
        'prompt': f"{prompt}\n\n{rules}\n\n{instructions}\n\n{DESCRIPTION_RULES}",
    }, timeout=(10, 360))
    response.raise_for_status()
    body = response.json()
    raw_response = body.get('response')
    if not isinstance(raw_response, str):
        raise ValueError('Ollama returned no response text.')
    if body.get('done_reason') == 'length':
        raise ModelResponseError('The model response was cut off.', raw_response)
    try:
        result = json.loads(raw_response)
    except json.JSONDecodeError as error:
        raise ModelResponseError('The model did not return valid JSON.', raw_response) from error
    if not isinstance(result, dict) or result.keys() != schema['properties'].keys():
        raise ModelResponseError('The model response does not match the JSON schema.', raw_response)
    def persian_text(value, required=True):
        if not isinstance(value, str):
            raise ModelResponseError('The model must return text for all narrative fields.', raw_response)
        value = value.strip()
        if value or required:
            persian_count = len(PERSIAN_LETTERS.findall(value))
            latin_count = len(LATIN_LETTERS.findall(value))
            if not persian_count or 2 * latin_count > persian_count or '\ufffd' in value:
                raise ModelResponseError('The model did not return complete text in Persian script.', raw_response)
        return value

    for field in ('physical_fa', 'visual_fa'):
        result[field] = persian_text(result[field])
    # Preserve the single narrative used by existing report and export tools.
    result['description_fa'] = f"کالبدی — {result['physical_fa']}\nبصری — {result['visual_fa']}"
    result['unjudgeable_fa'] = persian_text(result['unjudgeable_fa'], required=False)
    used = result.pop('evidence_refs')
    if not isinstance(used, list) or any(not isinstance(ref, str) or ref not in refs for ref in used):
        raise ModelResponseError('The model cited an unknown image reference.', raw_response)
    if not used and not result['unjudgeable_fa']:
        raise ModelResponseError('The model must cite a view or explain the limits of what is visible.', raw_response)
    result['evidence_image_ids'] = [refs[ref]['image_id'] for ref in dict.fromkeys(used)]
    return result


def describe_with_retry(*args):
    for attempt in range(2):
        try:
            options = {**OPTIONS, 'num_predict': RETRY_TOKENS} if attempt else OPTIONS
            result = describe(*args, options=options, retry=bool(attempt))
            result['attempt'] = attempt + 1
            return result
        except (ModelResponseError, requests.ConnectionError, requests.Timeout, requests.HTTPError) as error:
            if attempt or (isinstance(error, requests.HTTPError)
                           and error.response.status_code not in RETRYABLE_STATUS):
                raise
            print(f'  Retrying prompt: {error}', flush=True)
            if isinstance(error, requests.RequestException):
                time.sleep(2)


def run(bundle, output, model, limit=None):
    output = Path(output)
    with ZipFile(bundle) as archive:
        raw = archive.read('manifest.json')
        manifest = json.loads(raw)
        if manifest.get('schema_version') != 1 or set(manifest.get('prompts', {})) != set(LEVELS):
            raise ValueError('Unsupported bundle version or missing prompt levels.')
        if manifest.get('description_protocol') != DESCRIPTION_PROTOCOL:
            raise ValueError('This ZIP uses different prompts. Export a new point-text ZIP for v7.')
        points = manifest['points']
        point_ids = [point['point_id'] for point in points]
        if not points or len(point_ids) != len(set(point_ids)):
            raise ValueError('The bundle must have a nonempty list of unique point IDs.')
        context = manifest['prompt_context']
        prompts = dict(manifest['prompts'])
        identity = {'manifest_sha256': digest(raw), 'model': model_identity(model), 'options': OPTIONS,
                    'description_protocol': DESCRIPTION_PROTOCOL, 'description_rules': DESCRIPTION_RULES,
                    'retry_instructions': RETRY_INSTRUCTIONS, 'retry_num_predict': RETRY_TOKENS}
        if output.exists():
            document = json.loads(output.read_text(encoding='utf-8'))
            if document.get('run') != identity:
                raise ValueError('The bundle, prompt context, or model differs from the previous run. Choose a new output filename.')
        else:
            document = {'schema_version': 1, 'station_id': manifest['station_id'], 'run': identity,
                        'prompts': prompts, 'rules': manifest['rules'], 'prompt_context': context,
                        'points': {}, 'errors': {}}
        document['bundle_point_count'] = len(points)
        document['point_limit'] = limit
        partial = document.setdefault('partial_points', {})

        def save():
            temporary = output.with_suffix('.tmp')
            temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(output)

        print(f'Points in ZIP: {len(points)} | Points requested: {len(points[:limit])}', flush=True)
        for point in points[:limit]:
            point_id = point['point_id']
            if point_id in document['points']:
                continue
            checkpoint = partial.setdefault(point_id, {**point, 'texts': {}})
            texts = checkpoint['texts']
            try:
                refs = {f'V{index}': view for index, view in enumerate(point['views'], 1)}
                if not refs:
                    raise ValueError('This point has no images in the bundle.')
                images = []
                for view in refs.values():
                    content = archive.read(view['path'])
                    if digest(content) != view['sha256']:
                        raise ValueError(f"Image {view['image_id']} does not match its checksum in the manifest.")
                    images.append(base64.b64encode(content).decode('ascii'))
            except (ValueError, KeyError, TypeError) as error:
                document['errors'][point_id] = {'detail': str(error)}
                print(f'{point_id}: {error}', flush=True)
                save()
                continue
            prompt_errors = document['errors'].get(point_id, {}).get('levels', {})
            connection_lost = False
            for level in LEVELS:
                if level in texts:
                    continue
                print(f'{point_id}: running {level}.', flush=True)
                try:
                    texts[level] = describe_with_retry(
                        point, prompts[level], manifest['rules'], context, refs, images, model)
                except (ValueError, KeyError, TypeError, requests.RequestException) as error:
                    entry = {'detail': str(error)}
                    if isinstance(error, ModelResponseError):
                        entry['raw_response'] = error.raw_response
                    if isinstance(error, requests.RequestException):
                        entry['kind'] = 'ollama_request'
                    prompt_errors[level] = entry
                    connection_lost = isinstance(error, requests.ConnectionError)
                    print(f'{point_id}/{level}: {error}', flush=True)
                else:
                    prompt_errors.pop(level, None)
                if prompt_errors:
                    document['errors'][point_id] = {'levels': prompt_errors}
                else:
                    document['errors'].pop(point_id, None)
                save()
                if connection_lost:
                    break
            if all(level in texts for level in LEVELS):
                document['points'][point_id] = partial.pop(point_id)
                document['errors'].pop(point_id, None)
                print(f'{point_id}: saved descriptions for all three prompt levels.', flush=True)
            save()
            if connection_lost:
                print('Ollama is unreachable. Start it again and rerun with the same ZIP and output to resume.', flush=True)
                break
    print(f"Completed points: {len(document['points'])} | Points with errors: {len(document['errors'])}", flush=True)
    return document


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('--output', type=Path, default=Path('point-text-results-v7.json'))
    parser.add_argument('--model', default='qwen3-vl:8b-instruct')
    parser.add_argument('--limit', type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be positive')
    run(args.bundle, args.output, args.model, args.limit)
