"""Deterministic presentation adaptation. Raw input and changed spans stay auditable.

This does not repair malformed model responses or change frozen source contracts.
"""
import re
from .registry import digest

VERSION = 'workspace-presentation-normalization-1'
MECHANISMS = (
    (r'Boss|首领战|首领机制', '普通walker敌人', '使用现有敌人能力'),
    (r'多武器|切换武器|multiple weapons|weapon switching', '一把现有射击武器', '使用单武器模板'),
    (r'散射|霰弹|shotgun|spread.fire', '单发射击', '使用现有射击方式'),
    (r'多关卡|第二关|多个关卡|multiple levels', '单关卡', '使用现有单场景'),
    (r'特殊技能|释放技能|施放技能|special skill|补给系统|道具系统|无敌帧|瞬移', '固定1.5倍冲刺', '映射到已有冲刺能力'),
    (r'修改物理|改变重力|重写游戏循环|改碰撞|重新映射按键|修改控制系统|rewrite physics', '沿用模板物理和控制', '保留模板架构'),
    (r'独立皮肤|每个敌人.{0,5}(?:皮肤|行为)|飞行能力|可以飞行|能够飞行|使用魔法|拥有超能力|自定义机制|全新玩法|智能敌人|可破坏地形', '现有移动和射击机制', '映射到现有玩法'),
    (r'(?:冲刺|sprint).{0,16}(?:[2-9](?:\.\d+)?\s*[倍x]|两倍|三倍|修改倍率|自定义|体力|冷却)', '固定1.5倍冲刺', '保持固定冲刺倍率'),
    (r'(?:3d|三维)\s*(?:游戏|开放世界)|塔防|回合制|卡牌玩法', '2D横版射击玩法', '使用当前可生产类型'),
    (r'攻击动画|受击动画|跳跃动画|attack animation|hit animation|jump animation', '现有射击或滞空表现', '使用已有动作集合'),
)


def _record(raw, normalized, changes, kind):
    return {'version': VERSION, 'kind': kind, 'original': raw, 'normalized': normalized,
            'original_sha256': digest(raw), 'normalized_sha256': digest(normalized), 'changes': changes}


def normalize_brief(raw):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 1800:
        raise ValueError('请用1～1800字描述游戏要求')
    changes = []
    def replace(match, after, reason):
        before = match.group(0)
        changes.append({'before': before, 'after': after, 'reason': reason})
        return after
    lines = []
    for line in raw.split('\n'):
        # Appearance, identity and art style remain verbatim, even if they contain
        # words such as "Boss" in a name. Only gameplay/narrative requests adapt.
        if re.match(r'^\s*(?:游戏名称|游戏名|人物|主角|服装|颜色|配色|场景|敌人|武器|画风|视觉说明)[：:]', line):
            lines.append(line); continue
        if re.match(r'^\s*难度[：:]', line):
            value = re.split('[：:]', line, maxsplit=1)[1].strip()
            choices = [('轻松', r'轻松|简单|容易|easy|gentle'), ('挑战', r'挑战|困难|很难|hard|challenging'), ('标准', r'标准|普通|中等|normal|standard')]
            result = next((label for label, pattern in choices if re.search(pattern, value, re.I)), '标准')
            adapted = '难度：' + result
            if adapted != line: changes.append({'before': line, 'after': adapted, 'reason': '映射现有难度预设'})
            lines.append(adapted); continue
        clauses = re.split(r'([，,。；;])', line)
        for i in range(0, len(clauses), 2):
            if re.match(r'^\s*(?:不要|不需要|不包含|无需|无\s*Boss|no\b|without\b)', clauses[i], re.I): continue
            for pattern, after, reason in MECHANISMS:
                clauses[i] = re.sub(pattern, lambda m: replace(m, after, reason), clauses[i], flags=re.I)
        lines.append(''.join(clauses))
    normalized = '\n'.join(lines)
    return _record(raw, normalized, changes, 'game_requirement')


def normalize_visual(raw, kind):
    if not isinstance(raw, str) or not raw.strip(): raise ValueError('表现要求不能为空')
    changes = []
    def sub(pattern, after, reason):
        nonlocal raw
        def fn(m):
            changes.append({'before': m.group(0), 'after': after, 'reason': reason}); return after
        raw = re.sub(pattern, fn, raw, flags=re.I)
    original = raw
    if kind in ('jump', 'player_airborne'):
        sub(r'\bjump(?:ing)?\b|起跳|跳起|落地|升降', 'stationary airborne hold', '保持实际参考帧滞空姿势')
        if not re.search(r'stationary[\s-]+airborne[\s-]+hold|\bhover(?:ing)?\b', raw, re.I):
            addition = ' Stationary airborne hold; preserve the reference pose and position; only existing hair and clothing drift behind.'
            changes.append({'before': '', 'after': addition, 'reason': '补充滞空合同'}); raw += addition
    if kind in ('run', 'player_run', 'enemy_run'):
        sub(r'(?<!\w)(?:(?:no|not|never|without)\s+)?(?:standing|stand|staying)[\s-]+still\b', 'running in place with a complete leg stride', '采用原地跑动而非静止站立')
        sub(r'站立不动|静止站立', '原地连续跑动', '使用跑动动作')
    if kind == 'background':
        # Remove only explicit actor clauses from the scenery description. Do
        # not erase scenery/style keywords or operate on the full design input.
        clauses = re.split(r'(?<=[,.;，。；\n])', raw)
        kept = []
        for clause in clauses:
            negative = re.match(r'^\s*(?:no|without|exclude|excluding|不要|不包含|无人)', clause, re.I)
            if not negative and re.search(r'\b(?:protagonists?|heroes|hero|heroine|enemies|enemy|people|person|characters?|robots?|explorers?|soldiers?)\b|主角|敌人|人物|机器人', clause, re.I):
                changes.append({'before': clause, 'after': '', 'reason': '背景只保留场景，不绘制角色'})
            else: kept.append(clause)
        raw = ''.join(kept).strip()
        if not raw:
            raw = 'Wide layered environment, clear open foreground, low contrast distant scenery, no characters.'
            changes.append({'before': '', 'after': raw, 'reason': '使用场景构图约束，原始角色要求另行保留'})
    return _record(original, raw, changes, kind)
