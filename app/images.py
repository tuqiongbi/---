import base64
import binascii
import io
import os
from PIL import Image, ImageOps, UnidentifiedImageError

def clean_photo(value):
    if not isinstance(value,str) or "," not in value: raise ValueError("请选择照片。")
    try:
        raw=base64.b64decode(value.split(",",1)[1],validate=True)
        with Image.open(io.BytesIO(raw), formats=("JPEG","PNG","WEBP")) as im:
            if im.format not in ("JPEG","PNG","WEBP") or getattr(im,"n_frames",1)!=1:
                raise ValueError("仅接受单帧 JPEG、PNG 或 WebP 照片。")
            if im.width*im.height>16_000_000: raise ValueError("图片像素过大。")
            im=ImageOps.exif_transpose(im)
            im.thumbnail((1800,1800))
            im.info.clear()
            buf=io.BytesIO()
            im.convert("RGB").save(buf,"JPEG",quality=88)
    except (UnidentifiedImageError,binascii.Error,OSError,Image.DecompressionBombError) as e:
        raise ValueError("图片无法读取，请使用 JPEG 或 PNG。") from e
    return "data:image/jpeg;base64,"+base64.b64encode(buf.getvalue()).decode()



def inference_photo(photo):
    """Render a bounded model input from the normalized evidence; never alter stored evidence."""
    setting = os.getenv("VISION_MAX_SIDE") or ("672" if os.getenv("LOCAL_INFERENCE") == "1" else "0")
    edge = int(setting)
    if edge == 0:
        return photo
    if not 224 <= edge <= 1800:
        raise ValueError("VISION_MAX_SIDE 须为 0 或 224–1800。")
    with Image.open(io.BytesIO(base64.b64decode(photo.split(",",1)[1]))) as source:
        if max(source.size) <= edge:
            return photo
        source.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        result=io.BytesIO()
        source.convert("RGB").save(result,"JPEG",quality=88)
    return "data:image/jpeg;base64,"+base64.b64encode(result.getvalue()).decode()
