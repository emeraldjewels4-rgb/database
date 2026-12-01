.PHONY: all deploy selftest explorer coins clean

all: deploy

deploy: selftest explorer coins
	@echo "Deploy gate passed; running full deployment"

selftest:
	@echo "=== Running selftests ==="
	@bash scripts/selftest.sh || exit 1

explorer:
	@echo "=== Running explorer checks ==="
	@bash scripts/explorer.sh || exit 1

coins:
	@echo "=== Running coins check ==="
	@bash scripts/coins-check.sh || exit 1

clean:
	rm -rf dist/ node_modules/
