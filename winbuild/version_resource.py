"""Generate both Windows version strings and numeric fields from one version."""
from pathlib import Path

from tracefs.version import VERSION


def resource(directory: Path, name: str = "TraceFS") -> Path:
    numbers = (*map(int, VERSION.split(".")), 0)
    if len(numbers) != 4 or not all(0 <= n <= 65535 for n in numbers):
        raise ValueError("Expected major.minor.patch")
    path = directory / "version.txt"
    path.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=63, flags=0,
                   OS=0x40004, fileType=1, subtype=0, date=(0,0)),
  kids=[StringFileInfo([StringTable('080404B0', [
    StringStruct('FileDescription', '{name} 文件检索与归档'),
    StringStruct('FileVersion', '{VERSION}'),
    StringStruct('InternalName', '{name}'),
    StringStruct('OriginalFilename', '{name}.exe'),
    StringStruct('ProductName', 'TraceFS'),
    StringStruct('ProductVersion', '{VERSION}')
  ])]), VarFileInfo([VarStruct('Translation', [2052, 1200])])]
)""", encoding="utf-8")
    return path
