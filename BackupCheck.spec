from pathlib import Path

project = Path(SPECPATH)
analysis = Analysis(
    [str(project / "packaging" / "launch_backupcheck.py")],
    pathex=[str(project / "src")],
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="BackupCheck",
    console=False,
    upx=False,
)
distribution = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    name="BackupCheck",
    upx=False,
)
