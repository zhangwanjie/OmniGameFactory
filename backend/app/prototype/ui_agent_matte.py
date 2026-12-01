"""Conservative UI-only green edge matte. Does not infer or paint missing hair."""
from statistics import median


def green_hair_matte(image):
    from PIL import Image
    rgb=image.convert('RGB');w,h=rgb.size;pixels=list(rgb.getdata())
    corners=[rgb.getpixel((x,y)) for x in (0,1,w-2,w-1) for y in (0,1,h-2,h-1)]
    background=tuple(int(median(p[c] for p in corners)) for c in range(3))
    if background[1]-max(background[0],background[2])<100:
        raise ValueError('UI hair matte requires verified green corners')
    result=[];restored=0;soft=0;hair_roi=0
    for pos,(r,g,b) in enumerate(pixels):
        old_key=g>80 and g-max(r,b)>40 and g>r*1.25 and g>b*1.25
        if not old_key:
            result.append((r,g,b,255));continue
        # Flat saturated green stays transparent. Mixed pale hair pixels retain
        # continuous alpha rather than being deleted by a binary color test.
        alpha=max(0.0,min(1.0,(max(r,b)-25)/110))
        if alpha<=0:
            result.append((0,0,0,0));continue
        channels=[max(0,min(255,round((v-(1-alpha)*bg)/alpha))) for v,bg in zip((r,g,b),background)]
        # Suppress green spill only on the formerly keyed edge pixels. Untouched
        # opaque foreground pixels above retain their original RGB exactly.
        channels[1]=min(channels[1],round(max(channels[0],channels[2])*1.04+6))
        a=round(alpha*255);result.append((*channels,a));restored+=a>0;soft+=0<a<255
        x,y=pos%w,pos//w
        if a>0 and 45<=x<245 and 45<=y<155:hair_roi+=1
    out=Image.new('RGBA',rgb.size);out.putdata(result)
    return out,{'profile':'ui_green_soft_hair_v2','background_rgb':background,
      'restored_edge_pixels':restored,'soft_edge_pixels':soft,'restored_in_fixed_hair_roi':hair_roi,
      'all_legacy_opaque_pixels_preserved':True,'foreground_reconstruction':False}
