"""Build a code-only overlay offline, or verify a staged backend without modifying it."""
import argparse
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
FINANCE = Path('apps/finance')
FILES = (
    'warehouse_file_registration.py', 'warehouse_review_manifest.py',
    'warehouse_bill_parser.py', 'warehouse_bill_formats.py', 'warehouse_bill_matching.py',
    'warehouse_bill_uploads.py', 'warehouse_billing_evidence.py', 'warehouse_fee_models.py',
    'management/commands/index_fee_bookings.py', 'migrations/0031_warehouse_booking_reference.py',
    'migrations/0032_merge_fee_booking.py',
)


def build(output):
    sources = {}
    for name in FILES:
        path = FINANCE / name
        source = HERE / path.name if name.startswith('migrations/0032_') else HERE.parents[1] / 'backend' / path
        sources[path.as_posix()] = source.read_bytes()
    with ZipFile(output, 'x', ZIP_DEFLATED) as package:
        for path, content in sources.items():
            package.writestr(path, content)


def verify(root, code, reviews, tenant, count):
    expected = {(FINANCE / name).as_posix() for name in FILES}
    pattern = rf'var/warehouse_bills/review/{tenant}/[a-f0-9]{{64}}\.json'
    with ZipFile(code) as package, ZipFile(reviews) as private:
        names = set(private.namelist())
        if set(package.namelist()) != expected or len(package.namelist()) != len(expected):
            raise ValueError('处理费代码包清单不符')
        if not (len(names) == len(private.namelist()) == count > 0) or not all(
                re.fullmatch(pattern, name) for name in names):
            raise ValueError('私有复核资料数量、租户或路径不符')
        for archive in (package, private):
            for path in archive.namelist():
                if (root / path).read_bytes() != archive.read(path):
                    raise ValueError('服务文件与已核准制品不一致')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('build').add_argument('code', type=Path)
    check = commands.add_parser('verify')
    check.add_argument('root', type=Path)
    check.add_argument('code', type=Path)
    check.add_argument('reviews', type=Path)
    check.add_argument('--tenant', required=True, type=int)
    check.add_argument('--count', required=True, type=int)
    args = parser.parse_args()
    if args.action == 'build':
        build(args.code)
    else:
        verify(args.root, args.code, args.reviews, args.tenant, args.count)
