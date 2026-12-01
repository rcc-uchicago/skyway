#!/bin/sh
#SBATCH --job-name=vertex-image-check2
#SBATCH --account=rcc-gcp
#SBATCH --nodes=1
#SBATCH --time=00:20:00
#SBATCH --constraint=t1

skyway_transfer genai_check.py
source ai-env/bin/activate
python3 ~/genai_check.py
