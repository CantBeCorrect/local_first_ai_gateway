from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"custom_components/local_first_ai_gateway"))
from recommendations import recommendations


class AdviceTests(unittest.TestCase):
    def test_support_thresholds_current_profile_and_read_only(self):
        sample = {"workload":{"profile":"voice","kind":"voice","model":"test"},
                  "counts":{"nearMiss":4,"cloud":9,"requests":20,"rated":2,"rating_cut_off":2}}
        cfg = {"cloudEnabled":True,"audioSileroVadEnabled":True}
        self.assertEqual(recommendations([sample], cfg, {}, {}), [])
        sample["counts"]["cloud"] = 20
        original = deepcopy((sample,cfg))
        advice = recommendations([sample], cfg, {}, {})
        self.assertEqual(advice[0]["trial"],"850 ms")
        self.assertEqual((sample,cfg), original)
        sample["workload"]["profile"]="voice-private"
        self.assertFalse(recommendations([sample], cfg, {}, {}))
        sample["counts"].update(rated=30,rating_cut_off=9)
        self.assertEqual(recommendations([sample], cfg, {}, {})[0]["confidence"],"Moderate")

    def test_configured_thresholds_and_disable(self):
        samples = [{"workload": {"kind": "voice"}, "counts": {"completed": 12, "heavyLoad": 4}}]
        for rule in ({"performance_advice_enabled": False}, {"performance_advice_min_samples": 13},
                     {"performance_advice_min_matches": 5}, {"performance_advice_min_percent": 34}):
            self.assertEqual(recommendations(samples, {}, rule, {}), [])
        options = {"performance_moderate_min_samples": 12, "performance_moderate_min_matches": 4}
        self.assertEqual(recommendations(samples, {}, options, {})[0]["confidence"], "Moderate")

    def test_speech_resumption_prevents_early_recheck_advice(self):
        sample = {"workload": {"kind": "voice"}, "counts": {"pauseRuns": 20, "heldRecheck": 6}}
        cfg = {"audioSmartTurnEnabled": True}
        self.assertEqual(recommendations([sample], cfg, {}, {})[0]["trial"], "200 ms")
        for reason in ("resumed", "turnTimeout"):
            sample["counts"][reason] = 1
            self.assertFalse(recommendations([sample], cfg, {}, {}))
            del sample["counts"][reason]

    def test_no_downgrade_of_extended_protections(self):
        s={"workload":{"schema":"extended","tools":"True"},"counts":{"rating_wrong_action":5,"rated":12}}
        self.assertEqual(recommendations([s],{},{},{}),[])
        s["workload"]["schema"]="standard"
        self.assertEqual(recommendations([s],{},{},{})[0]["trial"], "simple")


if __name__=="__main__":
    unittest.main()
