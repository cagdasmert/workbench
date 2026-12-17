from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import modelctld as d


def _cfg(roots: dict[str, Path]):
    return types.SimpleNamespace(roots=roots, default=next(iter(roots)))


class CatalogSearchTest(unittest.TestCase):
    def test_catalog_search_reaches_catalog_handler(self) -> None:
        item = types.SimpleNamespace(id="org/m", pipeline_tag="asr", downloads=1, likes=0)
        api = mock.Mock()
        api.list_models.return_value = [item]
        hub = types.SimpleNamespace(HfApi=lambda: api)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg({"internal": Path(tmp)})
            with mock.patch.object(d, "_cfg", return_value=cfg), \
                    mock.patch.object(d.mc, "_hf", return_value=hub):
                out = d.h_search({"q": ["whisper"]})
        self.assertEqual(out["results"][0]["repo"], "org/m")
        self.assertEqual(api.list_models.call_args.kwargs["search"], "whisper")


class ModelsLocationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        roots = {}
        for name in ("internal", "external"):
            root = Path(self.tmp.name) / name
            (root / "models--a--b").mkdir(parents=True)
            roots[name] = root
        patcher = mock.patch.object(d, "_cfg", return_value=_cfg(roots))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_models_location_filter(self) -> None:
        out = d.h_models({"location": ["external"]})
        self.assertEqual(len(out["models"]), 1)
        self.assertEqual(out["models"][0]["location"], "external")

    def test_models_without_location_lists_all_roots(self) -> None:
        self.assertEqual(len(d.h_models({})["models"]), 2)

    def test_models_unknown_location_is_400(self) -> None:
        with self.assertRaises(d.ApiError) as cm:
            d.h_models({"location": ["Kingston"]})
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("internal", str(cm.exception))
        self.assertIn("external", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
