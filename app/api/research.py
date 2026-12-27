"""Read-only analyses of frozen scoring runs and user-supplied pedestrian geometry."""
from itertools import combinations
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from scipy.stats import spearmanr

from app.models.evaluation import PROMPT_LEVELS
from app.prompts.rubrics import INDICES_METADATA
from app.services.benchmark_service import MODELS, benchmark_report, score, metrics
from app.services.network_service import analyze_network

router = APIRouter(prefix='/api/stations/{station_id}')


class NetworkInput(BaseModel):
    network: dict
    step: int = Field(default=25, ge=5, le=100)
    scores: dict | None = None
    split: Literal['pilot','main'] = 'pilot'
    model: str = MODELS[0]
    level: Literal['BASE','GUIDED','EXPERT'] = 'EXPERT'


@router.post('/network-preview')
def network_preview(station_id: str, body: NetworkInput, request: Request):
    service = request.app.state.collection
    service.station(station_id)
    allowed = [i['image_id'] for i in service.images(station_id) if i['review_status']=='ACCEPTED']
    scores = {}
    provenance = None
    if body.scores is not None:
        report = benchmark_report(service, station_id, body.scores, body.split)
        if body.model not in MODELS:
            raise ValueError('مدل ناشناخته است.')
        scores = {iid: rows.get(body.level,{}).get('overall_quality')
                  for iid, rows in report['scores'][body.model].items()}
        provenance = dict(dataset_split=body.split, cohort_id=report['cohort_id'], model=body.model, level=body.level,
                          identity=report['identities'][body.model])
    result = analyze_network(station_id,body.network,body.step,scores,allowed)
    result['network']['scoring'] = provenance
    result['network']['summary'] = result['summary']
    return result


class Runs(BaseModel):
    runs: list[dict] = Field(min_length=2, max_length=3)


@router.post('/repeatability')
def repeatability(station_id: str, body: Runs, request: Request):
    service = request.app.state.collection
    runs = body.runs
    first = runs[0]
    ids = [run.get('run_id') for run in runs]
    if not all(isinstance(key,str) and key for key in ids) or len(set(ids)) != len(ids):
        raise ValueError('فایل‌ها باید شناسهٔ اجرای مستقل و متفاوت داشته باشند. از اسکریپت جدید استفاده کنید.')
    if any(run.get(k) != first.get(k) for run in runs for k in ('cohort_id','identities')):
        raise ValueError('بسته، نسخهٔ مدل یا محیط اجرا در فایل‌ها یکسان نیست.')
    cohort = service.repo.validation_cohort(station_id,first.get('cohort_id') if isinstance(first.get('cohort_id'),str) else '')
    split = cohort.get('dataset_split','validation')
    for run in runs:
        benchmark_report(service,station_id,run,split)
    rows = []
    for model in MODELS:
        for level in PROMPT_LEVELS:
            for key in (*INDICES_METADATA,'overall_quality'):
                common = []
                for image in cohort['images']:
                    iid = image['image_id']
                    values = [score(run['predictions'][model].get(iid,{}).get(level,{}),key) for run in runs]
                    if None not in values:
                        common.append(values)
                pairs = []
                for a,b in combinations(range(len(runs)),2):
                    pairs.append(dict(runs=[ids[a],ids[b]], **metrics([v[a] for v in common],
                        [v[b] for v in common],ordinal=True)))
                rows.append(dict(model=model,level=level,indicator=key,common=len(common),
                    exact=sum(len(set(v))==1 for v in common),pairs=pairs))
    return dict(cohort_id=first['cohort_id'], runs=ids, identities=first['identities'],
                images=len(cohort['images']), results=rows)


class GreenComparison(BaseModel):
    pilot: dict
    segmentation: dict


@router.post('/greenery')
def greenery(station_id: str, body: GreenComparison, request: Request):
    report = benchmark_report(request.app.state.collection,station_id,body.pilot,'pilot')
    source = body.segmentation
    images = source.get('images')
    if (source.get('cohort_id') != report['cohort_id'] or not isinstance(images,dict)
            or not isinstance(source.get('model'),str) or not source['model']):
        raise ValueError('خروجی تفکیک تصویر و امتیاز باید متعلق به یک بستهٔ پایلوت باشند.')
    gvi = {}
    for image in report['manifest']['images']:
        iid = image['image_id']
        if iid not in images:
            continue
        item = images[iid]
        if not isinstance(item,dict) or item.get('sha256') != image['sha256']:
            raise ValueError('تصویر با بستهٔ اولیه سازگار نیست.')
        n,total = item.get('vegetation'), item.get('pixels')
        if type(n) is not int or type(total) is not int or not (0 <= n <= total and 0 < total <= 10**9):
            raise ValueError('تعداد پیکسل معتبر نیست.')
        gvi[iid] = 100*n/total
    if not gvi or len(gvi)!=len(images):
        raise ValueError('شناسهٔ عکس‌ها را با بستهٔ پایلوت کنترل کنید.')
    common = [iid for iid in report['indicators']['vegetation_greenery']['common_image_ids'] if iid in gvi]
    x = [gvi[iid] for iid in common]
    results = []
    for model in MODELS:
        for level in PROMPT_LEVELS:
            y = [score(report['scores'][model][iid][level],'vegetation_greenery') for iid in common]
            rho = None
            if len(x)>=5 and min(len(set(x)),len(set(y)))>1:
                rho = float(spearmanr(x,y).statistic)
            results.append(dict(model=model,level=level,rho=rho))
    return dict(cohort_id=report['cohort_id'], model=source['model'], revision=source.get('revision'), gvi=gvi,
                common_image_ids=common, results=results)
