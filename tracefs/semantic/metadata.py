"""Image metadata is optional. Never treat file or snapshot time as EXIF time."""
from datetime import datetime
import struct


def taken_date(data):
    # JPEG APP1 / TIFF DateTimeOriginal. Unrecognised data stays unknown.
    if not data.startswith(b"\xff\xd8"):
        return None
    try:
        p=2
        while p+10<=len(data) and data[p]==255:
            mark=data[p+1]
            size=int.from_bytes(data[p+2:p+4],"big")
            if mark==225 and data[p+4:p+10]==b"Exif\0\0":
                break
            if size<2 or mark in (217,218):
                return None
            p+=size+2
        else:
            return None
        raw=data[p+10:p+2+size]
        endian={b"II":"<",b"MM":">"}[raw[:2]]
        def num(fmt,off):
            return struct.unpack_from(endian+fmt,raw,off)[0]
        if num("H",2)!=42:
            return None
        def entry(off,tag,fmt,count):
            for n in range(min(num("H",off),1024)):
                k=off+2+n*12
                if num("H",k)==tag and num("H",k+2)==fmt and num("I",k+4)==count:
                    return num("I",k+8)
            raise KeyError
        exif=entry(num("I",4),0x8769,4,1)
        field=entry(exif,0x9003,2,20)
        return datetime.strptime(raw[field:field+19].decode("ascii"),"%Y:%m:%d %H:%M:%S").date().isoformat()
    except (KeyError,ValueError,OverflowError,struct.error,IndexError):
        return None
