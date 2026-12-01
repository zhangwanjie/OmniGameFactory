"""Host-only adaptation of the existing verified Z-Image API graph."""
import copy
from app.planning.catalog import digest


def one(graph, kind):
    found = [n for n in graph.values() if n['class_type'] == kind]
    if len(found) != 1:
        raise ValueError('Ambiguous verified graph role: ' + kind)
    return found[0]['inputs']


def image_workflow(original, prompts, asset_type, namespace, seed):
    if asset_type not in {'portrait', 'character_sheet'}:
        raise ValueError('Only character images are enabled')
    graph = copy.deepcopy(original)
    sampler = one(graph, 'KSampler')
    positive, negative = sampler['positive'][0], sampler['negative'][0]
    if positive == negative or any(graph[n]['class_type'] != 'CLIPTextEncode' for n in (positive, negative)):
        raise ValueError('Verified conditioning links changed')
    graph[positive]['inputs']['text'] = prompts[asset_type+'_prompt']
    graph[negative]['inputs']['text'] = prompts[asset_type+'_negative_prompt']
    latent = one(graph, 'EmptySD3LatentImage')
    size = (768, 1024) if asset_type == 'portrait' else (1536, 768)
    latent.update(width=size[0], height=size[1], batch_size=1)
    if sampler['steps'] != 9 or sampler['cfg'] != 1.0:
        raise ValueError('Verified Z-Image sampler changed')
    sampler['seed'] = seed
    one(graph, 'SaveImage')['filename_prefix'] = namespace + '/' + asset_type
    return {'asset_type': asset_type, 'prompt': graph, 'seed': seed, 'size': list(size),
        'workflow_version': 'verified-zimage-m3a+character-layout-1', 'workflow_sha256': digest(graph),
        'positive_prompt': prompts[asset_type+'_prompt'],
        'negative_prompt': prompts[asset_type+'_negative_prompt'],
        'negative_prompt_effective': False,
        'negative_conditioning': 'existing negative CLIPTextEncode filled; original CFG=1.0 means no negative guidance effect'}


def verify_history(pid, value, graph):
    if not value['status']['completed'] or value['status']['status_str'] != 'success':
        raise ValueError('ComfyUI execution did not succeed')
    if value['prompt'][1] != pid or value['prompt'][2] != graph:
        raise ValueError('ComfyUI prompt/history binding mismatch')
    images = [im for n in value['outputs'].values() for im in n.get('images', [])]
    if len(images) != 1 or images[0].get('type') != 'output':
        raise ValueError('Expected one real output PNG')
    return images[0]
