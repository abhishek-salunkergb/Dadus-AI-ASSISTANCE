# -*- mode: python ; coding: utf-8 -*-
import dis
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

# Build-time workaround for CPython 3.10.0 dis._unpack_opargs bug (bpo-45711)
def _safe_unpack_opargs(code):
    extended_arg = 0
    for i in range(0, len(code), 2):
        op = code[i]
        if op >= dis.HAVE_ARGUMENT:
            arg = code[i + 1] | extended_arg
            extended_arg = (arg << 8) if op == dis.EXTENDED_ARG else 0
        else:
            arg = None
            extended_arg = 0
        yield (i, op, arg)

dis._unpack_opargs = _safe_unpack_opargs

ROOT = Path(r"C:\Dadus AI Agent")
PKG_DIR = ROOT / "release" / "packaging"

hidden = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "sqlalchemy.sql.default_comparator",
    "sqlalchemy.dialects.sqlite",
    "pydantic",
    "pydantic_settings",
    "pycaw",
    "pycaw.pycaw",
    "comtypes",
    "comtypes.client",
    "comtypes.gen",
    "win32api",
    "win32gui",
    "win32con",
    "win32com",
    "win32com.client",
    "win32timezone",
    "pythoncom",
    "pywintypes",
    "speech_recognition",
    "pyaudio",
    "webrtcvad",
    "openai",
    "httpx",
    "httpcore",
    "anyio",
    "anyio._backends._asyncio",
    "websockets",
    "webview",
    "PIL",
] + collect_submodules("app")

excludes = [
    "tensorflow",
    "keras",
    "torch",
    "torchvision",
    "torchaudio",
    "matplotlib",
    "jupyter",
    "jupyterlab",
    "ipykernel",
    "ipython",
    "notebook",
    "django",
    "flask",
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langgraph",
    "scipy",
    "pandas",
    "sklearn",
    "cv2",
    "tkinter",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "customtkinter",
    "tensorboard",
    "grpc",
    "werkzeug",
    "IPython",
    "jedi",
    "parso",
    "nbformat",
    "nbconvert",
    "pytest",
]

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "app" / "ui" / "static"), r"app\ui\static"),
        (str(ROOT / ".env.example"), "."),
    ],
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DADUS AI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(PKG_DIR / "dadus_ai.ico"),
    version=str(PKG_DIR / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DADUS AI",
)
