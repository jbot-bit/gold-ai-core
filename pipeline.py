# pipeline.py
# End-to-end pipeline runner
# Runs: run.py -> indicators.py -> htf_regime.py -> setups.py -> label.py -> edge_miner.py -> ai_edge_discovery.py

from __future__ import annotations

import os
import sys
import subprocess
import logging

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)

logger = logging.getLogger(__name__)


def run_script(script_name: str, description: str) -> bool:
    """Run a Python script and return True if successful."""
    logger.info(f"=== {description} ===")
    logger.info(f"Running: {script_name}")
    
    try:
        result = subprocess.run(
            [sys.executable, script_name],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            capture_output=True,
            text=True,
            check=True
        )
        
        if result.stdout:
            logger.info(result.stdout)
        
        logger.info(f"✓ {description} completed successfully")
        return True
        
    except subprocess.CalledProcessError as e:
        logger.error(f"✗ {description} failed")
        logger.error(f"Error: {e.stderr}")
        if e.stdout:
            logger.error(f"Output: {e.stdout}")
        return False
    except Exception as e:
        logger.error(f"✗ {description} failed with exception: {e}")
        return False


def main():
    """Run the complete pipeline."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    
    logger.info("=" * 60)
    logger.info("TRADING PIPELINE - END TO END")
    logger.info("=" * 60)
    
    scripts = [
        ("run.py", "Data Ingestion (CSV -> Parquet)"),
        ("indicators.py", "Indicators & Sessions"),
        ("htf_regime.py", "HTF Regime (Optional)"),
        ("setups.py", "ORB Break Detection"),
        ("label.py", "Trade Labeling"),
        ("edge_miner.py", "Rule-Based Edge Discovery"),
        ("ai_edge_discovery.py", "ML-Based Edge Discovery"),
    ]
    
    failed = []
    
    for script, description in scripts:
        script_path = os.path.join(base_dir, script)
        
        if not os.path.exists(script_path):
            if script == "htf_regime.py":
                logger.warning(f"⚠ {script} not found - skipping (optional)")
                continue
            else:
                logger.error(f"✗ {script} not found")
                failed.append(script)
                continue
        
        success = run_script(script, description)
        
        if not success:
            failed.append(script)
            logger.error(f"Pipeline stopped due to failure in {script}")
            break
    
    logger.info("=" * 60)
    
    if failed:
        logger.error(f"Pipeline FAILED. Failed scripts: {', '.join(failed)}")
        sys.exit(1)
    else:
        logger.info("Pipeline completed successfully!")
        sys.exit(0)


if __name__ == "__main__":
    main()

