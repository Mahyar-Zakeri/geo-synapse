"""Optional Colab tool. Install transformers, torch and pillow separately."""
import argparse
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

MODEL = 'nvidia/segformer-b0-finetuned-cityscapes-1024-1024'


def run(bundle, output, model=MODEL):
    import torch
    from PIL import Image
    from transformers import AutoImageProcessor, AutoModelForSemanticSegmentation

    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    processor = AutoImageProcessor.from_pretrained(model)
    net = AutoModelForSemanticSegmentation.from_pretrained(model).to(device).eval()
    classes = [int(k) for k,v in net.config.id2label.items() if v.strip().lower() == 'vegetation']
    if len(classes)!=1:
        raise ValueError('Model must have a single vegetation class.')
    with ZipFile(bundle) as archive:
        raw = archive.read('validation-manifest.json')
        manifest = json.loads(raw)
        if manifest.get('dataset_split') != 'pilot':
            raise ValueError('Select the pilot scoring ZIP.')
        identity = dict(cohort_id=hashlib.sha256(raw).hexdigest(), model=model,
                        revision=getattr(net.config, '_commit_hash', None), vegetation_class=classes[0])
        document = dict(**identity, images={})
        if output.exists():
            document = json.loads(output.read_text(encoding='utf8'))
            if any(document.get(k)!=v for k,v in identity.items()):
                raise ValueError('Different model or bundle. Use another output path.')
        for view in manifest['images']:
            iid = view['image_id']
            if iid in document['images']:
                continue
            data = archive.read(view['path'])
            if hashlib.sha256(data).hexdigest()!=view['sha256']:
                raise ValueError('Image mismatch: '+iid)
            img = Image.open(io.BytesIO(data)).convert('RGB')
            with torch.inference_mode():
                inputs = processor(images=img,return_tensors='pt').to(device)
                mask = processor.post_process_semantic_segmentation(
                    net(**inputs),target_sizes=[(img.height,img.width)])[0]
                count = (mask==classes[0]).sum().item()
            document['images'][iid] = dict(sha256=view['sha256'], vegetation=count, pixels=mask.numel())
            temp = output.with_suffix('.tmp')
            temp.write_text(json.dumps(document),encoding='utf8')
            temp.replace(output)
            print(iid, round(100*count/mask.numel(),2), flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('bundle',type=Path)
    parser.add_argument('--output',type=Path,default=Path('greenery.json'))
    parser.add_argument('--model',default=MODEL)
    args = parser.parse_args()
    run(args.bundle,args.output,args.model)
