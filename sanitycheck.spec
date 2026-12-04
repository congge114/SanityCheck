# -*- mode: python ; coding: utf-8 -*-
from __future__ import annotations

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('static', 'static'), ('suites', 'suites')],
    hiddenimports=[
        'aiosqlite',
        'httpx', 'httpcore', 'h2', 'hpack', 'hyperframe', 'socksio',
        'uvicorn.logging',
        'uvicorn.loops.auto', 'uvicorn.loops.asyncio',
        'uvicorn.protocols.http.auto', 'uvicorn.protocols.http.h11_impl',
        'uvicorn.protocols.http.httptools_impl',
        'uvicorn.protocols.websockets.auto', 'uvicorn.protocols.websockets.websockets_impl',
        'uvicorn.lifespan.on',
        'yaml', 'jsonschema', 'referencing', 'platformdirs',
        'multipart', 'python_multipart',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

# onedir is the default. For a onefile variant, pass a.binaries and a.datas
# directly to EXE, remove exclude_binaries=True, and remove the COLLECT step.
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='SanityCheck',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
bundle = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='SanityCheck')
