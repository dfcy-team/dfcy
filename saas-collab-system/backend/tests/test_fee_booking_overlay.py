"""The Aliyun finance branch needs its own merge migration and private review data."""
from pathlib import Path
import runpy
from zipfile import ZipFile

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / 'deploy' / 'fee-booking'


def test_aliyun_overlay(tmp_path):
    tool = runpy.run_path(str(DEPLOY / 'overlay.py'))
    archive = tmp_path / 'overlay.zip'
    tool['build'](archive)
    with ZipFile(archive) as package:
        names = set(package.namelist())
        assert len(names) == 11
        assert 'apps/finance/warehouse_review_manifest.py' in names
        assert 'apps/finance/warehouse_file_registration.py' in names
        assert all(name.startswith('apps/finance/') and name.endswith('.py') for name in names)
        assert 'apps/finance/management/commands/index_fee_bookings.py' in names
        assert 'apps/finance/warehouse_billing_evidence.py' in names
        package.extractall(tmp_path)
    migrations = tmp_path / 'apps/finance/migrations'
    merge = runpy.run_path(str(migrations / '0032_merge_fee_booking.py'))['Migration']
    assert merge.operations == []
    assert set(merge.dependencies) == {('finance', '0030_platform_return_observations'),
                                       ('finance', '0031_warehouse_booking_reference')}
    assert (migrations / '0031_warehouse_booking_reference.py').is_file()
    with pytest.raises(FileExistsError):
        tool['build'](archive)


def test_verify_rejects_missing_or_changed_dependencies(tmp_path):
    tool = runpy.run_path(str(DEPLOY / 'overlay.py'))
    code, reviews = tmp_path / 'code.zip', tmp_path / 'private.zip'
    tool['build'](code)
    with ZipFile(code) as package:
        package.extractall(tmp_path)
    private_file = 'var/warehouse_bills/review/7/' + 'a' * 64 + '.json'
    with ZipFile(reviews, 'w') as package:
        package.writestr(private_file, '{}')
    verify = tool['verify']
    with pytest.raises(ValueError):
        verify(tmp_path, code, reviews, 7, 14)
    with pytest.raises(FileNotFoundError):
        verify(tmp_path, code, reviews, 7, 1)
    (tmp_path / private_file).parent.mkdir(parents=True)
    (tmp_path / private_file).write_text('{}')
    verify(tmp_path, code, reviews, 7, 1)
    with pytest.raises(ValueError):
        verify(tmp_path, code, reviews, 8, 1)
    (tmp_path / private_file).write_text('{"changed":true}')
    with pytest.raises(ValueError):
        verify(tmp_path, code, reviews, 7, 1)
    (tmp_path / private_file).write_text('{}')
    (tmp_path / 'apps/finance/warehouse_bill_matching.py').write_text('older version')
    with pytest.raises(ValueError):
        verify(tmp_path, code, reviews, 7, 1)
