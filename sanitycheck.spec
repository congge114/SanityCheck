# -*- mode: python ; coding: utf-8 -*-
from __future__ import annotations

import os
import sys
from PyInstaller.utils.hooks import collect_data_files

desktop_imports = ['webview']
desktop_excludes = []
desktop_datas = collect_data_files('webview', subdir='js')
app_icon = None
if sys.platform == 'darwin':
    desktop_imports += ['webview.platforms.cocoa', 'objc', 'Foundation', 'AppKit', 'WebKit']
    desktop_excludes = ['winforms', 'edgechromium', 'mshtml', 'cef', 'gtk', 'qt', 'android']
    if os.path.exists('assets/SanityCheck.icns'):
        app_icon = 'assets/SanityCheck.icns'
elif sys.platform == 'win32':
    desktop_imports += ['webview.platforms.winforms', 'webview.platforms.edgechromium', 'clr', 'pythonnet']
    desktop_excludes = ['cocoa', 'cef', 'gtk', 'qt', 'android']
    if os.path.exists('assets/SanityCheck.ico'):
        app_icon = 'assets/SanityCheck.ico'

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('static', 'static'), ('suites', 'suites')] + desktop_datas,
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
    ] + desktop_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[f'webview.platforms.{backend}' for backend in desktop_excludes],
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
    console=False,
    icon=app_icon,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
bundle = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='SanityCheck')

_app_version = '3.5.10'
try:
    _version_ns = {}
    with open('core/version.py', 'r', encoding='utf-8') as _version_file:
        exec(compile(_version_file.read(), 'core/version.py', 'exec'), _version_ns)
    _app_version = str(_version_ns.get('APP_VERSION', _app_version))
except Exception:
    pass

if sys.platform == 'darwin':
    app = BUNDLE(
        bundle,
        name='SanityCheck.app',
        icon=app_icon,
        bundle_identifier='com.sanitycheck.app',
        info_plist={
            'CFBundleName': 'SanityCheck',
            'CFBundleDisplayName': 'SanityCheck',
            'CFBundleShortVersionString': _app_version,
            'CFBundleVersion': _app_version,
            'NSHighResolutionCapable': True,
            'LSMinimumSystemVersion': '12.0',
            'NSAppTransportSecurity': {'NSAllowsLocalNetworking': True},
        },
    )
