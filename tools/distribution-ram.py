#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-only
"""Destructive installer endpoint, ONLY in the authenticated offline RAM image.

Stock boot/calibration partitions 1-25 are retained except LNX (22), written
last. Derive the UDA extent from the verified Mocha GPT.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import shutil

spec=importlib.util.spec_from_file_location('layout',Path(__file__).with_name('grow-app-offline.py'))
layout=importlib.util.module_from_spec(spec);spec.loader.exec_module(layout)
DISK='/dev/mmcblk0'
APP='/dev/mmcblk0p26'
AP1='/dev/mmcblk0p27'
UDA='/dev/mmcblk0p29'
STATE=Path('/run/mocha-install-state.json')
DATA_MOUNT=Path('/mnt/mocha-install-data')
WIFI_CAPTURE=Path('/run/mocha-install-wifi')
DATA_SAFETY_BYTES=256*1024**2
MAX_DATA_BYTES=16*1024**3
DUAL_APP_SECTORS = 640 * 1024**2 // 512
DUAL_STOCK = [
    (26, 'APP', 524288, DUAL_APP_SECTORS),
    (27, 'AP1', 1835008, DUAL_APP_SECTORS),
    *layout.OLD[2:],
]
# Keep the stock AP1 extent intact, align the following partitions at 1 MiB.
DUAL_TARGET = [
    layout.NEW[0],
    (27, 'AP1', 6815744, DUAL_APP_SECTORS),
    (28, 'CAC', 8126464, 786432),
    (29, 'UDA', 8912896, 0),
]


def validate_expanded_bytes(value):
    if type(value) is not int or not 0<value<MAX_DATA_BYTES:
        raise ValueError('Invalid expanded data budget')
    return value


def required_data_space(archive_bytes,expanded_bytes):
    return archive_bytes+validate_expanded_bytes(expanded_bytes)+DATA_SAFETY_BYTES


def check_data_space(available,archive_bytes,expanded_bytes):
    required=required_data_space(archive_bytes,expanded_bytes)
    if available<required:
        raise RuntimeError('Insufficient UDA space: available='+str(available)+
            ' required='+str(required)+' (archive='+str(archive_bytes)+
            ' expanded='+str(expanded_bytes)+' safety='+str(DATA_SAFETY_BYTES)+')')
    return required


def run(*args):
    return subprocess.run(args,check=True,capture_output=True,text=True)


def guard():
    if os.geteuid()!=0 or not Path('/etc/mocha-distribution-ram').is_file():
        raise RuntimeError('Distribution RAM environment required')
    if 'rdinit=/init' not in Path('/proc/cmdline').read_text().split():
        raise RuntimeError('RAM boot argument missing')
    model=Path('/sys/firmware/devicetree/base/compatible').read_bytes().split(b'\0')
    if b'nvidia,mocha' not in model and b'xiaomi,mocha' not in model:
        raise RuntimeError('Mocha device tree required')
    return layout.offline(expected_size=None)


def target_layout(parts, last_usable):
    if [part['number'] for part in parts]!=list(range(1,30)):
        raise RuntimeError('Unsupported partition numbers; no writes made')
    ordered=sorted(parts,key=lambda part:part['start'])
    if any(left['start']+left['sectors']>right['start']
           for left,right in zip(ordered,ordered[1:])):
        raise RuntimeError('Overlapping GPT partitions; no writes made')
    bounds=[(p['number'],p['name'],p['start'],p['sectors']) for p in parts[-4:]]
    def fit_uda(geometry):
        number, name, start, _ = geometry[-1]
        return geometry[:-1] + [(number, name, start, last_usable-start+1)]

    for source, expected in (
        (layout.OLD, layout.NEW), (layout.NEW, layout.NEW),
        (DUAL_STOCK, DUAL_TARGET), (DUAL_TARGET, DUAL_TARGET),
    ):
        if bounds == fit_uda(source):
            target = fit_uda(expected)
            break
    else:
        geometries = ', '.join(f'{name}={start}+{count}' for _, name, start, count in bounds)
        raise RuntimeError('Unsupported GPT layout; no writes made ('+geometries+')')
    if target[-1][3] < 1024**3//512:
        raise RuntimeError('Insufficient space for a 3 GiB APP and UDA')
    return target


def plan():
    cid=guard()
    if 'GNU tar' not in run('tar','--version').stdout:
        raise RuntimeError('GNU tar with xattrs/ACL support required before any writes')
    run('xz','--version')
    disk_bytes=int(run('blockdev','--getsize64',DISK).stdout)
    if run('blockdev','--getss',DISK).stdout.strip()!='512':
        raise RuntimeError('Expected 512-byte eMMC sectors')
    with open(DISK,'rb',buffering=0) as disk:
        headers,table=layout.read_gpt(disk,disk_bytes)
    last_usable=headers[0][1][8]
    parts=layout.partition_list(table,headers[0][1][12],last_usable)
    target=target_layout(parts,last_usable)
    lnx=next(p for p in parts if p['number']==22)
    if (lnx['name'],lnx['start'],lnx['sectors'])!=('LNX',393216,40960):
        raise RuntimeError('Unexpected LNX geometry')
    if any(p['start']+p['sectors']>524288 for p in parts if p['number']<=25):
        raise RuntimeError('Protected partitions overlap the target system')
    emmc = Path('/sys/class/block/mmcblk0/device/name').read_text().strip()
    return {'cid':cid,'emmc':emmc,'disk_bytes':disk_bytes,'gpt_sha256':layout.digest(table),
            'partitions':parts,'target':target,'app_bytes':3*1024**3}


def writable():
    run('blockdev','--setrw',DISK)
    for number in (22,26,27,28,29):run('blockdev','--setrw',DISK+'p'+str(number))


def readonly():
    for number in (22,26,27,28,29):
        subprocess.run(['blockdev','--setro',DISK+'p'+str(number)],capture_output=True)
    subprocess.run(['blockdev','--setro',DISK],capture_output=True)


def captured_wifi(current):
    metadata=json.loads((WIFI_CAPTURE/'device.json').read_text())
    data=WIFI_CAPTURE/'brcm/brcmfmac4354-sdio.nvidia,mocha.txt'
    if (metadata.get('cid')!=current['cid'] or metadata.get('gpt_sha256')!=current['gpt_sha256']
            or data.is_symlink() or not data.is_file()):
        raise RuntimeError('Target Wi-Fi board data is unavailable or belongs to another device')
    if hashlib.sha256(data.read_bytes()).hexdigest()!=metadata.get('sha256'):
        raise RuntimeError('Captured Wi-Fi board data failed verification')
    return data


def capture_wifi(args):
    current=plan()
    if STATE.exists() or WIFI_CAPTURE.exists():
        raise RuntimeError('Existing installer state must be inspected before capturing board data')
    mount=Path('/mnt/mocha-source-app');mount.mkdir(parents=True,exist_ok=True)
    temporary=Path(tempfile.mkdtemp(prefix='mocha-wifi-',dir='/run'))
    try:
        board_spec=importlib.util.spec_from_file_location('board_data',Path(__file__).with_name('extract-board-data.py'))
        board=importlib.util.module_from_spec(board_spec);board_spec.loader.exec_module(board)
        def extract_partition(device):
            run('mount', '-t', 'ext4', '-o', 'ro,noload', device, str(mount))
            try:
                board.extract(mount, temporary)
            finally:
                run('umount', str(mount))

        source = 'APP'
        try:
            extract_partition(APP)
        except board.BoardDataNotFound:
            geometry = [(p['number'], p['name'], p['start'], p['sectors'])
                        for p in current['partitions'][-4:-2]]
            if geometry != DUAL_STOCK[:2]:
                raise
            source = 'AP1'
            try:
                extract_partition(AP1)
            except board.BoardDataNotFound:
                raise RuntimeError('Wi-Fi board data not found in APP or AP1; no partition writes attempted') from None
            except subprocess.CalledProcessError as error:
                if error.cmd[0] != 'mount':
                    raise
                raise RuntimeError('Wi-Fi board data not found in APP and AP1 could not be mounted read-only; '
                                   'no partition writes attempted') from None
        data=temporary/'brcm/brcmfmac4354-sdio.nvidia,mocha.txt'
        metadata={'cid':current['cid'],'gpt_sha256':current['gpt_sha256'],
                  'sha256':hashlib.sha256(data.read_bytes()).hexdigest()}
        (temporary/'device.json').write_text(json.dumps(metadata)+'\n')
        (temporary/'device.json').chmod(0o600)
        temporary.rename(WIFI_CAPTURE)
    finally:
        if temporary.exists():shutil.rmtree(temporary)
    print(f'TARGET_WIFI_BOARD_DATA_CAPTURED ({source})')


def prepare(args):
    current=plan()
    if args.erase!='ERASE_APP_UDA' or current['gpt_sha256']!=args.gpt_sha256 or current['cid']!=args.cid:
        raise RuntimeError('Device identity/GPT/erase acknowledgement mismatch')
    if STATE.exists():raise RuntimeError('Install state already exists; inspect before retry')
    captured_wifi(current)
    target_ap1 = current['target'][1]
    move_ap1 = target_ap1[3] == DUAL_APP_SECTORS and any(
        part['number'] == 27 and part['start'] != target_ap1[2] for part in current['partitions']
    )
    if move_ap1:
        if not re.fullmatch('[a-f0-9]{64}', args.ap1_sha256 or ''):
            raise RuntimeError('Verified PC backup of AP1 required before relocation')
        with open(DISK+'p27', 'rb') as source:
            if hashlib.file_digest(source, 'sha256').hexdigest() != args.ap1_sha256:
                raise RuntimeError('AP1 no longer matches its PC backup')
    STATE.write_text(json.dumps({'phase':'preparing','cid':args.cid,'source_gpt_sha256':current['gpt_sha256']}))
    writable()
    try:
        with open(DISK,'r+b',buffering=0) as disk:
            headers,table=layout.read_gpt(disk,current['disk_bytes'])
            if layout.digest(table)!=current['gpt_sha256']:
                raise RuntimeError('GPT changed after planning')
            revised=layout.replace_bounds(table,headers[0][1][12],current['target'])
            changed=revised!=table
            if changed:
                if move_ap1:
                    ap1 = next(part for part in current['partitions'] if part['number']==27)
                    if (ap1['number'], ap1['start'], ap1['sectors']) != (27, 1835008, DUAL_APP_SECTORS):
                        raise RuntimeError('Unexpected source AP1 extent')
                    # The new extent occupies old UDA space. Keep the original AP1
                    # readable until its copy passes readback and both GPTs commit.
                    layout.move_backwards(disk, ap1['start']*512, target_ap1[2]*512,
                                          ap1['sectors']*512, lambda *_: None)
                    print('STOCK_AP1_RELOCATED_AND_VERIFIED', flush=True)
                for index in (1,0):
                    sector,fields=headers[index]
                    layout.write_at(disk,fields[10]*512,revised)
                    layout.write_at(disk,fields[5]*512,layout.replace_header_crc(sector,revised))
                    disk.flush();os.fsync(disk.fileno())
                if layout.read_gpt(disk,current['disk_bytes'])[1]!=revised:raise RuntimeError('GPT readback mismatch')
                import fcntl
                fcntl.ioctl(disk.fileno(),0x125f)
        for n,name,start,count in current['target']:
            node=Path('/sys/class/block')/f'mmcblk0p{n}'
            if (int((node/'start').read_text()),int((node/'size').read_text()))!=(start,count):
                raise RuntimeError('Kernel partition reread mismatch')
        # APP is restored as an exact 3 GiB ext4 image in the next phase.
        for number,label in ((28,'mocha-cache'),(29,'mocha-data')):
            run('mkfs.ext4','-F','-L',label,'-O','^64bit,^metadata_csum,^orphan_file',DISK+'p'+str(number))
        if changed and current['target'][1][3] != DUAL_APP_SECTORS:
            with open(DISK+'p27','r+b',buffering=0) as disk:
                layout.write_at(disk,0,b'\0'*(9009*512));os.fsync(disk.fileno())
        state=json.loads(STATE.read_text())
        state['phase']='prepared'
        STATE.write_text(json.dumps(state))
    finally:readonly()
    print('GPT_AND_DATA_FORMAT_VERIFIED')


def stream_write(device,size,expected):
    sha=hashlib.sha256();remaining=size
    with open(device,'r+b',buffering=0) as output:
        while remaining:
            data=sys.stdin.buffer.read(min(1024*1024,remaining))
            if not data:raise RuntimeError('Short image stream; leave device in RAM for recovery')
            layout.write_at(output,size-remaining,data);sha.update(data);remaining-=len(data)
        if sys.stdin.buffer.read(1):raise RuntimeError('Oversize image stream')
        output.flush();os.fsync(output.fileno())
    if sha.hexdigest()!=expected:raise RuntimeError('Source image checksum mismatch')
    with open(device,'rb',buffering=0) as stream:
        actual=hashlib.sha256();remaining=size
        while remaining:
            data=stream.read(min(1024*1024,remaining))
            if not data:raise RuntimeError('Short readback')
            actual.update(data);remaining-=len(data)
    if actual.hexdigest()!=expected:raise RuntimeError('Written image readback mismatch')


def write_app(args):
    guard()
    if json.loads(STATE.read_text())['phase']!='prepared':raise RuntimeError('Prepare phase required')
    writable()
    try:stream_write(APP,3*1024**3,args.sha256)
    finally:readonly()
    state=json.loads(STATE.read_text());state['phase']='app-verified';STATE.write_text(json.dumps(state))
    print('APP_3G_READBACK_VERIFIED')


def restore_data(args):
    guard()
    if json.loads(STATE.read_text())['phase']!='app-verified':raise RuntimeError('APP verification required')
    validate_expanded_bytes(getattr(args,'expanded_bytes',None))
    target=DATA_MOUNT;target.mkdir(parents=True,exist_ok=True)
    writable();mounted=False
    try:
        run('mount','-t','ext4',UDA,str(target));mounted=True
        usage=os.statvfs(target)
        check_data_space(usage.f_bavail*usage.f_frsize,args.bytes,args.expanded_bytes)
        archive=target/'.distribution-data.tar.xz'
        sha=hashlib.sha256();remaining=args.bytes
        with archive.open('xb') as stream:
            while remaining:
                data=sys.stdin.buffer.read(min(1024*1024,remaining))
                if not data:raise RuntimeError('Short data archive')
                stream.write(data);sha.update(data);remaining-=len(data)
            stream.flush();os.fsync(stream.fileno())
        if sys.stdin.buffer.read(1) or sha.hexdigest()!=args.sha256:
            raise RuntimeError('Data archive checksum mismatch')
        run('tar','--extract','--xz','--file',str(archive),'--directory',str(target),
            '--numeric-owner','--same-owner','--same-permissions','--xattrs','--xattrs-include=*','--acls')
        archive.unlink();os.sync()
    finally:
        if mounted:run('umount',str(target))
        readonly()
    state=json.loads(STATE.read_text());state['phase']='data-verified';STATE.write_text(json.dumps(state))
    print('DATA_RESTORED_AND_SYNCED')


def provision_wifi_nvram(root):
    """Give this installation a stable local MAC without shipping the donor MAC."""
    path=root/'usr/lib/firmware/brcm/brcmfmac4354-sdio.nvidia,mocha.txt'
    if not path.is_file() or path.is_symlink():
        raise RuntimeError('Mocha BCM4354 board NVRAM is missing')
    original=path.read_bytes()
    values=re.findall(rb'(?m)^macaddr=([^\r\n]*)',original)
    if values:
        if len(values)!=1 or not re.fullmatch(rb'02(?::[a-f0-9]{2}){5}',values[0]):
            raise RuntimeError('Unexpected MAC in the distribution NVRAM')
        return
    mac=b'02:'+os.urandom(5).hex(':').encode('ascii')
    fd,name=tempfile.mkstemp(prefix='.mocha-nvram-',dir=path.parent)
    temporary=Path(name)
    try:
        with os.fdopen(fd,'wb') as stream:
            os.fchmod(stream.fileno(),0o644)
            stream.write(original.rstrip()+b'\nmacaddr='+mac+b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def finalize(args):
    cid=guard()
    state=json.loads(STATE.read_text())
    if state['phase']!='data-verified':raise RuntimeError('Data restore required')
    if not 0<args.bytes<=40960*512:raise RuntimeError('Invalid LNX size')
    captured=captured_wifi({'cid':cid,'gpt_sha256':state.get('source_gpt_sha256')})
    # Fail closed before changing the default boot image.
    mount=Path('/mnt/mocha-install-app');mount.mkdir(parents=True,exist_ok=True)
    run('mount','-o','ro,noload',APP,str(mount))
    try:
        for name in ('etc/mocha-internal-debian','etc/mocha/default-login.json','boot/uImage-desktop','boot/mocha-desktop.dtb','boot/initramfs.cpio.gz'):
            if not (mount/name).is_file():raise RuntimeError('Incomplete root image: '+name)
        login=json.loads((mount/'etc/mocha/default-login.json').read_text())
        if login.get('schema')!=1 or login.get('username')!='mocha':
            raise RuntimeError('Unexpected default desktop account')
        if (mount/'var/lib/mocha-oobe/pending').exists():
            raise RuntimeError('Stale first-run gate in root image')
    finally:run('umount',str(mount))
    writable()
    try:
        # The base APP hash has already been verified. Personalize the
        # board NVRAM before the first real boot can probe brcmfmac.
        run('mount','-t','ext4',APP,str(mount))
        try:
            destination=mount/'usr/lib/firmware/brcm/brcmfmac4354-sdio.nvidia,mocha.txt'
            if (destination.is_symlink() or not destination.parent.is_dir()
                    or not destination.parent.resolve().is_relative_to(mount.resolve())):
                raise RuntimeError('Invalid Wi-Fi firmware destination')
            fd,name=tempfile.mkstemp(prefix='.mocha-nvram-',dir=destination.parent)
            temporary=Path(name)
            try:
                with os.fdopen(fd,'wb') as stream:
                    os.fchmod(stream.fileno(),0o644)
                    stream.write(captured.read_bytes());stream.flush();os.fsync(stream.fileno())
                temporary.replace(destination)
            finally:temporary.unlink(missing_ok=True)
        finally:
            run('umount',str(mount))
        print('WIFI_NVRAM_PERSONALIZED',flush=True)
        stream_write(DISK+'p22',args.bytes,args.sha256)
    finally:readonly()
    state=json.loads(STATE.read_text());state['phase']='complete';STATE.write_text(json.dumps(state))
    os.sync();print('INSTALL_WRITE_AND_READBACK_COMPLETE',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('plan','capture-wifi','prepare','write-app','restore-data','finalize'))
    p.add_argument('--cid');p.add_argument('--gpt-sha256');p.add_argument('--erase')
    p.add_argument('--ap1-sha256')
    p.add_argument('--sha256');p.add_argument('--bytes',type=int);p.add_argument('--expanded-bytes',type=int)
    a=p.parse_args()
    if a.action in ('write-app','restore-data','finalize'):
        if not re.fullmatch('[a-f0-9]{64}',a.sha256 or ''):p.error('SHA256 required')
    if a.action in ('restore-data','finalize') and not 0<(a.bytes or 0)<MAX_DATA_BYTES:p.error('Invalid size')
    if a.action=='restore-data':
        try:validate_expanded_bytes(a.expanded_bytes)
        except ValueError as error:p.error(str(error))
    if a.action=='plan':print(json.dumps(plan()))
    else:globals()[a.action.replace('-','_')](a)


if __name__=='__main__':main()
