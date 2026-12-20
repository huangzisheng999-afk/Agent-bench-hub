"""Offline regression including unchanged historical TK board tests (temporary fixtures only)."""
from pathlib import Path
import os
import shutil
import sys
import tempfile

ROOT=Path(__file__).resolve().parent
LEGACY=ROOT
MAIN="""tests_rain.py tests_instruments.py tests_webview2.py tests_focus.py app/tests/test_gauge_weather.py app/tests/test_geo_weather.py app/tests/test_personalize.py app/tests/test_cloudy_preview.py app/tests/test_weather_palette.py app/tests/test_rainy_gauges.py app/tests/test_snowy_gauges.py""".split()

def main():
    with tempfile.TemporaryDirectory(prefix='bench-rain-suite-',ignore_cleanup_errors=True) as home:
        tmp=Path(home)
        os.environ.update(AGENT_BENCH_HOME=str(tmp/'isolated-home'),PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',
                          PYTHONDONTWRITEBYTECODE='1')
        sys.path[:0]=[str(ROOT),str(ROOT/'app'),str(ROOT/'app/tests')]
        # Copy bundled compatibility fixtures into a disposable test root.
        old=Path('app/tests/test_penpot_design.py')
        for rel in ['app/tests/fixtures/bench-editable-gauges.penpot',
                    'app/tests/fixtures/bench-sunny-20s-no-peak.penpot',
                    'bench-ui-clarity.penpot','demo_bridge.py','plugin/ui.html']:
            (tmp/rel).parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(LEGACY/rel,tmp/rel)
        shutil.copyfile(ROOT/old,tmp/old)
        import pytest
        return pytest.main(['-p','no:cacheprovider','--tb=short','-q',*[str(ROOT/f) for f in MAIN],str(tmp/old)])

if __name__=='__main__':
    sys.exit(main())
