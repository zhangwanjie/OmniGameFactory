"""Render-only V5 background prompt; audit metadata never enters image conditioning."""
import json


def append_user_context(messages, context):
    """Preserve the Runtime's exact system/user envelope without dropping context."""
    if (not isinstance(messages, list) or len(messages) != 2
            or [m.get('role') for m in messages] != ['system', 'user']
            or any(set(m) != {'role', 'content'} or not isinstance(m['content'], str)
                   for m in messages)):
        raise ValueError('Expected the existing system/user envelope')
    return [dict(messages[0]), {'role': 'user', 'content': messages[1]['content']
            + '\n\n' + json.dumps(context, ensure_ascii=False, sort_keys=True, allow_nan=False)}]

V5_BRIEF = {
    'atmosphere': '明亮、低对比，不影响主角与敌人识别',
    'scene_theme': '具有前后景层次的分层感简洁远景',
    'style': '统一2D卡通风格',
    'world_direction': '轻科幻边境',
}

RENDER_BRIEF = (
    'Wide panoramic light science-fiction frontier landscape in a simple unified '
    '2D cartoon style. Bright soft lighting and low contrast, with layered distant '
    'scenery and an unobstructed gameplay foreground for readable characters. '
)


def compose_background(creative, visual_brief):
    if visual_brief != V5_BRIEF:
        raise ValueError('Unregistered background brief; review its rendering mapping first')
    if not isinstance(creative, dict) or set(creative) != {'prompt', 'negative_prompt'}:
        raise ValueError('Background prompt schema')
    if any(not isinstance(v, str) or not 1 <= len(v) <= 6000 for v in creative.values()):
        raise ValueError('Background prompt string')
    # Refuse the known metadata leakage rather than silently editing model output.
    forbidden = ('approved immutable', 'design_sha256', 'visual_brief', 'world_direction',
                 'scene_theme', '"atmosphere"', '"style"')
    if any(term in creative['prompt'].casefold() for term in forbidden):
        raise ValueError('Audit metadata in generated background prompt')
    return {'portrait_prompt': RENDER_BRIEF + creative['prompt'],
            'portrait_negative_prompt': creative['negative_prompt']}
