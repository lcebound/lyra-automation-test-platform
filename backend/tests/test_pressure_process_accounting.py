"""A recycled Windows PID must not charge unrelated processes to a Worker."""
import ctypes
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"scripts"))
import benchmark_central_capacity as capacity


@unittest.skipUnless(sys.platform=="win32","Windows process accounting")
class PressureProcessAccountingTests(unittest.TestCase):
    def test_parent_pid_reuse_excludes_older_unrelated_process_and_its_children(self):
        rows=[(10,1),(20,10),(30,10),(40,30),(50,20)]
        births={10:100,20:150,30:50,40:80,50:180}
        current=[0]
        def populate(pointer):
            if current[0]>=len(rows):
                return 0
            pointer._obj.pid,pointer._obj.parent=rows[current[0]]
            return 1
        def first(_handle,pointer):
            current[0]=0
            return populate(pointer)
        def following(_handle,pointer):
            current[0]+=1
            return populate(pointer)
        def times(handle,created,*_others):
            created._obj.value=births[handle]
            return 1
        kernel=SimpleNamespace(CreateToolhelp32Snapshot=Mock(return_value=999),
            Process32FirstW=Mock(side_effect=first),Process32NextW=Mock(side_effect=following),
            CloseHandle=Mock(),OpenProcess=Mock(side_effect=lambda _rights,_inherit,pid:pid if pid in births else 0),
            GetProcessTimes=Mock(side_effect=times))
        with patch.object(ctypes.windll,"kernel32",kernel):
            self.assertEqual(capacity.descendants([10]),{10,20,50})
            self.assertEqual(capacity.descendants([9999]),set())


class PressureCriteriaTests(unittest.TestCase):
    def test_no_http_requests_makes_http_slo_inapplicable_without_hiding_failures(self):
        from benchmark_platform_pressure import http_slo_passed
        self.assertTrue(http_slo_passed([],None,None,1))
        self.assertFalse(http_slo_passed([object()],None,1,1))
        self.assertFalse(http_slo_passed([object()],.1,.998,1))
        self.assertFalse(http_slo_passed([object()],1.1,1,1))
        self.assertTrue(http_slo_passed([object()],.5,1,1))


if __name__=="__main__":
    unittest.main()
