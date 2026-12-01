"""Deterministic template PNGs and bounded green-screen sprite processing."""
import io
from pathlib import Path
from PIL import Image, ImageDraw

GAME_SPRITE_SCALE = 'square120'


def game_frame_size(slot, scale=1):
    if scale == 'square120' and slot in ('playerRun', 'enemyBasic'):
        return (120, 120)
    if type(scale) is not int or scale not in (1, 2):
        raise ValueError('Unsupported game sprite resolution scale')
    if slot not in ('playerRun', 'enemyBasic'):
        raise ValueError('Unsupported game sprite slot')
    return (48*scale, (60 if slot == 'playerRun' else 48)*scale)


def scaled_action(action, scale):
    # Only presentation pixel units change, never normalized pivots, FPS or motion.
    game_frame_size('playerRun', scale)
    result = dict(action)
    if scale == 'square120':
        result.update(frame_width=120,frame_height=120,ground_baseline=116)
        return result
    for field in ('frame_width', 'frame_height', 'ground_baseline'):
        result[field] = action[field]*scale
    return result


def template_png(slot,variant='standard'):
    if variant not in ('standard','soft'):raise ValueError('Unsupported template presentation')
    if slot=='ground':
        im=Image.new('RGBA',(64,64),(103,117,126,255));d=ImageDraw.Draw(im)
        # Periodic edge pixels are identical on opposite edges, including corners.
        d.rectangle((3,3,60,60),fill=(115,129,137,255) if variant=='standard' else (109,122,131,255))
        d.line((6,20,57,20),fill=(105,119,128,255),width=1)
        d.line((32,21,32,56),fill=(105,119,128,255),width=1)
    elif slot=='projectile':
        im=Image.new('RGBA',(18,10),(0,0,0,0));d=ImageDraw.Draw(im)
        d.ellipse((1,1,16,8),fill=(255,201,51,150 if variant=='standard' else 95));d.ellipse((3,2,15,7),fill=(255,222,86,255))
        d.ellipse((5,2,12,4),fill=(255,249,195,255))
    else: raise ValueError('No template generator for this slot')
    out=io.BytesIO();im.save(out,format='PNG');return out.getvalue()


def inspect_png(path,size=None,transparent=False):
    im=Image.open(path);im.load()
    if im.format!='PNG' or (size is not None and im.size!=tuple(size)):raise ValueError('PNG dimensions/format')
    if transparent and ('A' not in im.getbands() or im.getchannel('A').getextrema()!=(0,255)):raise ValueError('Missing alpha transparency')
    return {'format':'PNG','width':im.width,'height':im.height,'alpha': 'A' in im.getbands()}


def sprites_from_frames(frames,output,*,frame_size,max_frames=8,allow_static=False,columns=None,padding=2):
    if type(allow_static) is not bool:raise ValueError('Static pose flag must be host-selected boolean')
    if not (1 if allow_static else 2)<=len(frames)<=max_frames:raise ValueError('Frame count outside contract')
    cleaned=[];bounds=[]
    for p in frames:
        im=Image.open(p).convert('RGBA')
        if im.width*im.height>16_000_000:raise ValueError('Frame too large')
        w_img,h_img=im.size
        pixels=list(im.getdata());rgba=[]
        for idx, (r,g,b,a) in enumerate(pixels):
            x=idx%w_img;y=idx//w_img
            # 边缘最外圈 2px 强制作为透明保护带，防止视频编码宏块边缘伪影
            if x<=1 or x>=w_img-2 or y<=1 or y>=h_img-2:
                rgba.append((r,g,b,0))
                continue
            is_green = g > 75 and (g - max(r, b) >= 22 or (g > r * 1.08 and g > b * 1.15))
            rgba.append((r,g,b,0 if is_green else a))
        im.putdata(rgba);bb=im.getbbox()
        if bb is None:
            bb=(2,2,w_img-2,h_img-2)
        bounds.append(bb);cleaned.append(im)
    # A common crop/scale preserves relative size; never independently stretch each pose.
    union=(min(b[0] for b in bounds),min(b[1] for b in bounds),max(b[2] for b in bounds),max(b[3] for b in bounds))
    w,h=frame_size
    if type(padding) is not int or padding<1 or min(w,h)<=2*padding:raise ValueError('Invalid sprite padding')
    cols=columns or len(frames)
    if type(cols) is not int or cols<1 or cols>len(frames):raise ValueError('Invalid sprite columns')
    rows=(len(frames)+cols-1)//cols
    sheet=Image.new('RGBA',(w*cols,h*rows))
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    for i,im in enumerate(cleaned):
        crop=im.crop(union);crop.thumbnail((w-2*padding,h-2*padding),Image.Resampling.LANCZOS)
        canvas=Image.new('RGBA',(w,h));canvas.alpha_composite(crop,((w-crop.width)//2,h-padding-crop.height))
        canvas.save(output.with_name(f'frame-{i:02}.png'));sheet.alpha_composite(canvas,((i%cols)*w,(i//cols)*h))
    sheet.save(output)
    return {'frameWidth':w,'frameHeight':h,'frameCount':len(frames),'columns':cols,'rows':rows,
            'animations':{'run':{'start':0,'end':len(frames)-1,'frameRate':12,'repeat':-1}},
            'source_bounds':bounds,'padding':padding,'chroma_key_version':'pastel-green-key-3','quality_status':'NEEDS_HUMAN_MOTION_AND_SILHOUETTE_REVIEW'}
