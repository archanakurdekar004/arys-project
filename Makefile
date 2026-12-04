# S = 7115
CSV ?= data/7115_data.csv
.PHONY: up install test demo load cost
up:      ; docker compose up -d db
install: ; pip install -r requirements.txt
test:    ; python -m pytest tests -v -p no:warnings
demo:    ; python scripts/demo.py $(CSV)
load:    ; python scripts/run_load_test.py
cost:    ; python scripts/cost_model.py
