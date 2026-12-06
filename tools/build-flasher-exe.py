#!/usr/bin/env python3
"""Build a single-file Windows GUI with Fastboot, OpenSSH and USB drivers."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--platform-tools', type=Path, required=True)
parser.add_argument('--output', type=Path, required=True)
parser.add_argument('--openssh', type=Path, required=True,
                    help='Extracted official Win32-OpenSSH x64 package')
parser.add_argument('--usb-drivers', type=Path, required=True,
                    help='Directory containing the signed Xiaomi Windows USB driver')
args = parser.parse_args()
drivers = args.usb_drivers.resolve()
if not any(drivers.rglob('*.cat')):
    parser.error('--usb-drivers must include the driver catalog')
hardware_ids = (r'USB\VID_18D1&PID_D00D', r'USB\VID_2717&PID_D00D')
driver_models = '\n'.join(path.read_text(encoding='utf-8-sig', errors='replace')
                          for path in drivers.rglob('*.inf')).upper()
if not all(hardware_id in driver_models for hardware_id in hardware_ids):
    parser.error('--usb-drivers must cover both Mocha Fastboot hardware IDs')
openssh = args.openssh.resolve()
ssh_files = [openssh / name for name in ('ssh.exe', 'ssh-keygen.exe', 'LICENSE.txt', 'NOTICE.txt')]
ssh_files += sorted(openssh.glob('*.dll'))
tools = Path(__file__).resolve().parent
platform_tools = args.platform_tools.resolve()
files = ('fastboot.exe', 'AdbWinApi.dll', 'AdbWinUsbApi.dll', 'libwinpthread-1.dll', 'NOTICE.txt')
with tempfile.TemporaryDirectory(prefix='mocha-flasher-build-') as temporary:
    work = Path(temporary)
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed', '--uac-admin',
               '--name', 'Mocha-Flasher', '--hidden-import', 'flash-distribution',
               '--distpath', str(args.output.resolve()), '--workpath', str(work/'work'),
               '--specpath', str(work), '--paths', str(tools)]
    command += ['--add-data', f'{drivers}:usb-drivers']
    for source in ssh_files:
        if not source.is_file():
            parser.error(f'Missing OpenSSH file: {source}')
        command += ['--add-data', f'{source}:openssh']
    for name in files:
        source = platform_tools/name
        if not source.is_file():
            parser.error(f'Missing platform-tools file: {source}')
        command += ['--add-data', f'{source}{":"}platform-tools']
    subprocess.run(command+[str(tools/'mocha-flasher-gui.py')], check=True)
