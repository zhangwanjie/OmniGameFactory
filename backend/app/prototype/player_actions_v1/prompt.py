"""Pure message preflight and final-video presentation checks; no model I/O."""
import copy
import json
import re

from app.prototype.background_prompt import append_user_context


PRESENTATION_LIMITS = (
    'Only adjust framing, motion and green margins; preserve the supplied '
    'immutable identity, equipment, palette and action contract.'
)
AIRBORNE_INSTRUCTION = (
    'The internal action identifier is metadata only. Describe this video as a '
    'stationary airborne hold or hover pose, never by copying that identifier. '
    'The body and weapon stay at fixed screen coordinates; only existing hair '
    'and coat fabric move. No takeoff, rising, falling, landing or travel.'
)


def validate_message_envelope(messages):
    if (type(messages) is not list or len(messages) != 2
            or any(type(m) is not dict or set(m) != {'role', 'content'}
                   or type(m.get('content')) is not str
                   or not m['content'].strip() for m in messages)
            or [m['role'] for m in messages] != ['system', 'user']):
        raise ValueError('ACTION_MESSAGES_INVALID: expected nonempty system/user pair')


def prepare_action_messages(original, feedback=None, *, action_id):
    validate_message_envelope(original)
    if feedback is not None and (type(feedback) is not str or not feedback.strip()):
        raise ValueError('ACTION_FEEDBACK_INVALID: nonempty text required')
    context = None
    if feedback is not None:
        context = {'presentation_feedback': feedback, 'limits': PRESENTATION_LIMITS}
        if action_id == 'jump':
            context['video_presentation'] = AIRBORNE_INSTRUCTION
    messages = append_user_context(original, context) if context is not None else copy.deepcopy(original)
    validate_action_messages(messages, original, feedback, action_id=action_id)
    return messages


def validate_action_source(messages, *, character_brief, reference_sha256, action):
    validate_message_envelope(messages)
    try:
        data = json.loads(messages[1]['content'])
    except ValueError as error:
        raise ValueError('ACTION_SOURCE_CONTEXT_INVALID') from error
    expected = {'visual_brief': character_brief, 'reference_sha256': reference_sha256,
                'action': action['action_id'], 'motion': action['motion']}
    if (type(data) is not dict or any(data.get(k) != v for k, v in expected.items())
            or not isinstance(data.get('composition'), str) or not data['composition'].strip()):
        raise ValueError('ACTION_SOURCE_CONTEXT_CHANGED')


def validate_action_messages(messages, original, feedback=None, *, action_id):
    """Check exact preservation, not a substring/keyword approximation."""
    validate_message_envelope(messages)
    validate_message_envelope(original)
    if messages[0] != original[0]:
        raise ValueError('ACTION_SYSTEM_CHANGED')
    if feedback is None:
        if messages != original:
            raise ValueError('ACTION_ORIGINAL_USER_CHANGED')
        return
    prefix = original[1]['content'] + '\n\n'
    if not messages[1]['content'].startswith(prefix):
        raise ValueError('ACTION_ORIGINAL_USER_CHANGED')
    expected = {'presentation_feedback': feedback, 'limits': PRESENTATION_LIMITS}
    if action_id == 'jump':
        expected['video_presentation'] = AIRBORNE_INSTRUCTION
    try:
        actual = json.loads(messages[1]['content'][len(prefix):])
    except (ValueError, TypeError) as error:
        raise ValueError('ACTION_FEEDBACK_CHANGED') from error
    if actual != expected:
        raise ValueError('ACTION_FEEDBACK_CHANGED')


def validate_video_presentation(prompt, *, action_id):
    """Validate only the final visual description, never the full Qwen input.

    Reference identity is still enforced by frozen inputs and the host graph's
    exact-reference instruction. This text check is not visual identity review.
    """
    if type(prompt) is not str or not prompt.strip() or len(prompt) > 6000:
        raise ValueError('ACTION_VIDEO_PROMPT_INVALID')
    if action_id == 'run':
        # Inspect each occurrence: a direct prohibition is not a requested pose.
        # Keep this narrow; never skip the rest of a sentence after a negation.
        phrase = r'\b(?:standing|stand|staying)[\s-]+still\b'
        for match in re.finditer(phrase, prompt, re.IGNORECASE):
            prefix = prompt[:match.start()]
            if not re.search(r'\b(?:no|without|never|not)\s+$', prefix, re.IGNORECASE):
                raise ValueError('RUN_VIDEO_FORBIDDEN_STANDING_STILL')
    if action_id == 'jump':
        if re.search(r'\bjump(?:ing)?\b', prompt, re.IGNORECASE):
            raise ValueError('AIRBORNE_VIDEO_FORBIDDEN_MOTION_WORD')
        if not re.search(r'\bstationary[\s-]+airborne[\s-]+hold\b|\bhover(?:ing)?\b',
                         prompt, re.IGNORECASE):
            raise ValueError('AIRBORNE_VIDEO_HOLD_REQUIRED')
