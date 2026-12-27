import io
import json
import unittest
from zipfile import ZipFile
from copy import deepcopy

import test_research as fixtures
from app.services.network_service import analyze_network, feature
from app.services.benchmark_service import MODELS, compare_indicator
from app.models.evaluation import PROMPT_LEVELS


def network(images=()):
    a,b,c,d = [[51.4,35.7],[51.401,35.7],[51.402,35.7],[51.403,35.7]]
    return dict(type='FeatureCollection', features=[
        feature('Point',a,entrance_id='A'),
        feature('LineString',[a,b],segment_id='AB',image_ids=list(images)),
        feature('LineString',[c,d],segment_id='CD'),
    ])


class NetworkTests(unittest.TestCase):
    def test_samples_and_isolation(self):
        report = analyze_network('S',network())
        s = report['summary']
        self.assertEqual(s['disconnected'],1)
        self.assertIsNone(s['weighted_quality'])
        self.assertAlmostEqual(s['accessible_length_m'][100],s['connected_m'])
        points = report['samples']['features']
        self.assertEqual(len(points),3)
        self.assertAlmostEqual(points[1]['properties']['distance_m']-points[0]['properties']['distance_m'],25)
        self.assertIsNone(report['network']['features'][2]['properties']['distance_m'])

    def test_partial_access_from_both_directions(self):
        data = network()
        data['features'][1]['geometry']['coordinates'][1] = [51.4035,35.7]
        data['features'].append(feature('Point',[51.4035,35.7],entrance_id='B'))
        report = analyze_network('S',data)
        self.assertAlmostEqual(report['summary']['accessible_length_m'][100],200)
        self.assertEqual(report['samples']['features'][-1]['properties']['entrance'],'B')

    def test_no_silent_snap_or_duplicate_assignment(self):
        data = network(['a'])
        data['features'][2]['properties']['image_ids']=['a']
        with self.assertRaises(ValueError):
            analyze_network('S',data,allowed_images=['a'])
        for xy in ([51.40001,35.7],[51,91],[None,0]):
            data=network()
            data['features'][0]['geometry']['coordinates']=xy
            with self.assertRaises(ValueError):
                analyze_network('S',data)

    def test_bootstrap_by_point(self):
        ids=[str(n) for n in range(10)]
        frozen={i:dict(point_id=int(i)//2,azimuth_heading=int(i)%2*90) for i in ids}
        cells={(model,level):{i:fixtures.ratings(3 if level=='EXPERT' else 1) for i in ids}
               for model in MODELS for level in PROMPT_LEVELS}
        human={i:{j:fixtures.ratings() for j in range(3)} for i in ids}
        stats=compare_indicator(frozen,MODELS,cells,human,'overall_quality')
        for ci in stats['paired_bootstrap'].values():
            self.assertEqual(ci['points'],5)
            self.assertEqual(ci['expert_minus_base_mae_ci95'],[-2,-2])


class WorkflowTests(unittest.TestCase):
    setUp = fixtures.ResearchTests.setUp
    tearDown = fixtures.ResearchTests.tearDown
    upload = fixtures.ResearchTests.upload
    accept = fixtures.ResearchTests.accept

    def post(self, endpoint, data=None):
        return self.client.post(f'/api/stations/{self.sid}/'+endpoint,json=data)

    def prepare(self,split='pilot',count=1):
        images=[]
        for i in range(count):
            image=self.upload(fixtures.test_image((10+40*i,20,80)),azimuth_heading=i*45).json()['image']
            self.accept(image['image_id'],split).raise_for_status()
            images.append(image)
        bundle=self.post(split+'-bundle')
        bundle.raise_for_status()
        with ZipFile(io.BytesIO(bundle.content)) as z:
            self.assertEqual(json.loads(z.read('validation-manifest.json'))['dataset_split'],split)
        data=dict(version=1,cohort_id=bundle.headers['X-Cohort-Id'],run_id='first',
                  identities={model:dict(runtime='test',digest=model) for model in MODELS},
                  predictions={model:{img['image_id']:{level:fixtures.ratings(i+1) for level in PROMPT_LEVELS}
                                      for i,img in enumerate(images)} for model in MODELS})
        return images,data

    def test_main_isolated_and_segment_scores(self):
        images,data=self.prepare('main',2)
        body=dict(network=network([img['image_id'] for img in images]),scores=data,split='main')
        result=self.post('network-preview',body)
        result.raise_for_status()
        self.assertEqual(result.json()['summary']['weighted_quality'],1.5)
        self.assertEqual(result.json()['summary']['coverage'],1)
        body['split']='pilot'
        self.assertEqual(self.post('network-preview',body).status_code,422)
        self.assertEqual(self.post('pilot-bundle').status_code,422)
        self.assertEqual(self.client.get(f'/api/stations/{self.sid}/survey-images').json()['images'],[])

    def test_repeatability_rejects_reused_run_and_tracks_missing(self):
        images,data=self.prepare(count=2)
        other=deepcopy(data)
        def compare():
            return self.post('repeatability',{'runs':[data,other]})
        self.assertEqual(compare().status_code,422)
        other['run_id']='second'
        rows=other['predictions'][MODELS[0]]
        rows[images[0]['image_id']]['BASE']['overall_quality']=None
        rows[images[1]['image_id']]['BASE']['overall_quality']=4
        result=compare()
        result.raise_for_status()
        stat=next(row for row in result.json()['results'] if row['indicator']=='overall_quality')
        self.assertEqual((stat['common'],stat['exact'],stat['pairs'][0]['mae']),(1,0,2))
        other['identities'][MODELS[0]]['runtime']='other'
        self.assertEqual(compare().status_code,422)

    def test_gvi_alignment(self):
        images,data=self.prepare(count=5)
        seg=dict(cohort_id=data['cohort_id'],model='fixture',images={
            img['image_id']:dict(sha256=img['stored_sha256'],vegetation=i,pixels=10) for i,img in enumerate(images)})
        body=dict(pilot=data,segmentation=seg)
        result=self.post('greenery',body)
        result.raise_for_status()
        self.assertAlmostEqual(result.json()['results'][0]['rho'],1)
        seg['images'][images[0]['image_id']]['pixels']=0
        self.assertEqual(self.post('greenery',body).status_code,422)

    def test_observed_absence_is_retained_outside_scoring(self):
        iid=self.upload().json()['image']['image_id']
        route='/api/images/'+iid+'/review'
        response=self.client.post(route,json={'status':'REJECTED','rejection_reason':'NO_SIDEWALK'})
        self.assertTrue(response.json()['sidewalk_absence_confirmed'])
        self.assertEqual(self.post('pilot-bundle').status_code,422)
        self.assertFalse(self.accept(iid,'pilot').json()['sidewalk_absence_confirmed'])

    def test_runner_resumes_only_its_own_checkpoint(self):
        from pathlib import Path
        from unittest.mock import patch
        from app.static.research import run_validation_scores as runner
        images,_=self.prepare()
        root=Path(self.tmp.name)
        bundle=root/'input.zip'
        bundle.write_bytes(self.post('pilot-bundle').content)
        ids={model:{'runtime':'test','digest':model} for model in MODELS}
        with patch.object(runner,'identities',return_value=ids), patch.object(runner,'evaluate',return_value=fixtures.ratings()) as evaluate:
            first=runner.run(bundle,root/'one.json')
            resumed=runner.run(bundle,root/'one.json')
            self.assertEqual(evaluate.call_count,6)
            second=runner.run(bundle,root/'two.json')
            self.assertEqual(evaluate.call_count,12)
            self.assertEqual(resumed['run_id'],first['run_id'])
            self.assertNotEqual(first['run_id'],second['run_id'])
            self.assertEqual(len(first['seconds']),6)
            self.post('repeatability',dict(runs=[first,second])).raise_for_status()

    def test_dashboard_summary_and_lazy_station_list(self):
        images,_=self.prepare()
        with fixtures.patch.object(self.service,'images',wraps=self.service.images) as reads:
            stations=self.client.get('/api/stations?include_summary=false').json()
            self.assertNotIn('summary',stations['stations'][0])
            self.assertEqual(reads.call_count,0)
            data=self.client.get(f'/api/stations/{self.sid}/points?include_images=true').json()
            self.assertEqual(reads.call_count,1)
            self.assertEqual(data['images'][0]['image_id'],images[0]['image_id'])
            self.assertEqual(data['summary']['accepted_images'],1)
