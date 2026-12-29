"""Build only the 0033–0035 migration delta for the Aliyun 0032 branch, offline."""
import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
MIGRATIONS = Path('apps/finance/migrations')
MAIN = HERE.parents[1] / 'backend' / MIGRATIONS
FILES = ('0033_bill_revision.py', '0034_actual_bill_plan.py', '0035_actual_temu_policy.py')


def build(baseline, output):
    for name, expected in [('0031_warehouse_booking_reference.py', MAIN),
                           ('0032_merge_fee_booking.py', HERE)]:
        if (baseline / MIGRATIONS / name).read_text('utf-8') != (expected / name).read_text('utf-8'):
            raise ValueError(f'基线不符，请先核对 {name}')
    paths = baseline / MIGRATIONS
    if not (paths / '0030_platform_return_observations.py').is_file() or any(
            p.name[:4].isdigit() and int(p.name[:4]) >= 32 and p.name != '0032_merge_fee_booking.py' for p in paths.glob('*.py')):
        raise ValueError('仅支持已核对的云端 0032 基线')
    files = {name: (MAIN / name).read_bytes() for name in FILES}
    dependency = b"('finance', '0031_warehouse_booking_reference')"
    if files[FILES[0]].count(dependency) != 1:
        raise ValueError('主线 0033 依赖已变化')
    files[FILES[0]] = files[FILES[0]].replace(dependency, b"('finance', '0032_merge_fee_booking')")
    with ZipFile(output, 'x', ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr((MIGRATIONS / name).as_posix(), data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path, help='已核对的离线后端源码副本')
    parser.add_argument('output', type=Path, help='新建的数据库迁移增量包')
    args = parser.parse_args()
    build(args.baseline, args.output)
