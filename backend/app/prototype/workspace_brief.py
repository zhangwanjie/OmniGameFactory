"""Scripted discussion presentation; deliberately NOT an LLM verdict or inference."""
import re
import time

from app.planning.design_normalizer import text_issues
from app.planning.engine import transition
from .workspace_design import session

EXAMPLE = '例如：我想做一个横版射击游戏。主角是穿蓝色外套的太空探险者，拿一把小型激光枪，在明亮的外星基地里对抗红色巡逻机器人，整体采用简洁的2D卡通风格。'


def validate_text(text):
    if not isinstance(text,str) or not text.strip() or len(text)>1800:
        raise ValueError('请用1～1800字描述游戏人物、场景和对战目标')
    gameplay=re.sub(r'^(?:画风|视觉说明)[：:].*$', '', text, flags=re.M)
    issues=text_issues({'workspace_brief':gameplay})
    if issues or re.search(r'(?:3d|三维)\s*(?:游戏|开放世界)|塔防|回合制|卡牌玩法',gameplay,re.I):
        raise ValueError('当前仅支持现有2D横版射击玩法，请调整超出模板能力的需求')
    return text


def proposal(text,title):
    validate_text(text)
    return ('游戏名称：'+title+'\n\n整体需求：\n'+text+
        '\n\n画风：简洁2D卡通\n难度：标准\n'
        '玩法：左右移动、单次跳跃、左右射击、固定1.5倍冲刺。\n'
        '动作：主角Run、Idle、滞空、Shoot；敌人Run。\n'
        '试玩规则：单场景、持续出现敌人，生命耗尽结束，支持重新开始。\n'
        '素材：角色设定图、敌人参考图、背景；地面和子弹沿用固定素材。')


def discussion(text):
    start=time.time()
    turns=[
        {'role':'planner','text':'先围绕你提供的人物、场景和对战目标，整理成一款横版射击游戏。'},
        {'role':'artist','text':'人物、敌人和场景的外观会以你的文字为依据，先准备参考图片，再制作动作素材。'},
        {'role':'architect','text':'游戏复用现有模板，保留移动、跳跃、射击和固定冲刺；不会在这一轮改写底层玩法。'},
        {'role':'tester','text':'生成后需要检查素材和动作，并在浏览器验证游戏；现在的讨论还不能证明这些检查已经通过。'},
        {'role':'planner','text':'方案已整理好。接下来请直接编辑确认文本；你确认后，才开始生成素材。'}]
    return {'kind':'scripted_demo','model_generated':False,'source_brief':text,
            'started_at':start,'interval_seconds':2.6,'complete_at':start+2.6*len(turns),'turns':turns}


def selection_value(raw, choices, *, suffix='', field_name):
    # Only a host-whitelisted option with an optional label suffix and a
    # punctuation-separated explanation. No fuzzy matching or silent fallback.
    keys=sorted(choices,key=len,reverse=True)
    match=re.fullmatch('('+ '|'.join(re.escape(k) for k in keys)+')'+
                      ('(?:'+re.escape(suffix)+')?' if suffix else '')+
                      r'(?:[，,。；;：:]\s*.*)?',raw.strip(),re.S)
    if not match:
        raise ValueError(field_name+'无法识别：'+raw+'；请选择'+ '、'.join(choices))
    selected=match.group(1)
    # A different explicit option inside the explanation is ambiguous.
    tail=raw[len(selected):]
    if any(k!=selected and k not in selected and k in tail for k in choices):
        raise ValueError(field_name+'包含多个选项，请明确选择一个')
    return choices[selected]


def structured(text):
    """Keep the full approved brief. Only explicit labelled choices are parsed.

    Narrative semantic extraction is left to the existing downstream prompt model,
    never fabricated by this scripted presentation layer.
    """
    validate_text(text)
    def field(names,default):
        match=re.search(r'^(?:'+names+r')[：:]\s*(.+)$',text,re.M)
        return match.group(1).strip() if match else default
    title=field('游戏名称|游戏名','我的横版射击游戏')
    style=field('画风','简洁2D卡通')
    styles={'像素':'pixel','简洁平面':'flat','简洁2D卡通':'cartoon','卡通':'cartoon'}
    difficulty=field('难度','标准')
    presets={'轻松':'gentle','标准':'standard','挑战':'challenging'}
    if not style.strip() or len(style)>600:raise ValueError('画风描述须为1～600字，不截断')
    # Legacy enum is only a compatibility carrier; original prose is authoritative.
    try:style_value=selection_value(style,styles,suffix='风格',field_name='画风')
    except ValueError:style_value='cartoon'
    difficulty_value=selection_value(difficulty,presets,suffix='难度',field_name='难度')
    envelope,state=session()
    fields={
        'sh_title':title,'sh_hero':field('人物|主角','按整体需求中的主角身份与外观制作'),
        'sh_clothing':field('服装','按整体需求中的服装和配色制作'),
        'sh_scene':field('场景','按整体需求中的场景制作'),
        'sh_enemy':field('对战目标|敌人','按整体需求中的对战目标制作普通walker敌人'),
        'sh_weapon':field('武器','只使用整体需求中明确描述的一把射击武器，不擅自增加装备'),
        'sh_projectile':'固定模板子弹','sh_style':style_value,'sh_asset_source':'description',
        'sh_difficulty':difficulty_value,'sh_level_mode':'baseline','sh_goal':'fixed_rules'}
    while state['current_question_id']!='review':
        key=state['current_question_id']
        state=transition(state,envelope,'answer',key,fields[key])
    state=transition(state,envelope,'complete')
    provenance={'kind':'host_adapter_from_user_confirmed_text','original_text':text,
                'defaulted_fields':[key for key in fields if key not in ('sh_title','sh_style','sh_difficulty')],
                'discussion_is_evidence':False,
                'parsed_selections':{'style':{'original':style,'value':style,'legacy_choice':style_value,'compatibility_only':True},
                                     'difficulty':{'original':difficulty,'value':difficulty_value}},
                'selection_rule':'free_visual_style_difficulty_whitelist_2'}
    return envelope,state,provenance
