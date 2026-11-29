#!/bin/bash
set -e

cd /app
exec python -u intg-broadlink/driver.py
