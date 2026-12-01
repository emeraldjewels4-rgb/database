# deploy/Makefile -- install / upgrade / verify / recon for one node.
#
# These four targets are the whole operator surface described in the README
# ("Install, upgrade, update"): install and upgrade are the same entry point,
# and update is `make upgrade`. Every target returns one of the shared exit
# codes: 0 PASS, 1 FAIL, 2 HARNESS ERROR, 3 BLOCKED, 4 NOT RUN.
#
# `make` with no target prints this usage and fails with 64.
#
# One caveat, and it is make's, not this file's: GNU make returns 0 on success
# and 2 whenever any recipe fails -- it has no way to return 3, 4 or 64. So the
# documented code is printed, twice (by deploy/bootstrap-deploy.sh and in make's
# own "*** [target] Error <n>" line), while the make process itself exits 0 or 2.
#
# For the code as a real exit status, run the same target through
# deploy/deploy, which drives this Makefile and exits with what the script
# recorded:
#
#   deploy/deploy verify NODE=linux   # exits 3, 4 or 64 -- make cannot
#   make verify NODE=linux            # same work, exits 0 or 2
#
# Where several checks run inside a target the worst severity wins; that
# combining happens in deploy/bootstrap-deploy.sh.
#
# The work lives in deploy/bootstrap-deploy.sh so that install, upgrade, verify
# and recon share one entry point rather than four copy-pasted procedures.

SHELL := /bin/bash
.DEFAULT_GOAL := usage

DEPLOY_DIR := $(patsubst %/,%,$(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
BOOTSTRAP := $(DEPLOY_DIR)/bootstrap-deploy.sh

# Node name; selects connectors/source-mariadb-<node>.json and friends.
NODE ?=

.PHONY: usage install upgrade verify recon node

usage:
	@printf '%s\n' \
	  'usage: make <target> NODE=<node>' \
	  '' \
	  '  install   fresh node, empty data directory: provision the database,' \
	  '            the Connect worker and the connectors, then verify' \
	  '  upgrade   existing node, schema-only mode: additive migrations only,' \
	  '            no table drops, connectors re-registered under the same names' \
	  '  verify    run this node against the shared checks (worst severity wins)' \
	  '  recon     read-only drift report from scripts/recon_check.py' \
	  '' \
	  'exit: 0 PASS, 1 FAIL, 2 HARNESS ERROR, 3 BLOCKED, 4 NOT RUN, 64 usage' \
	  '' \
	  'make itself can only exit 0 or 2; for the real code run' \
	  'deploy/deploy <target> NODE=<node>' >&2
	@exit 64

# Guard for the targets that act on exactly one named node.
node:
	@if [ -z '$(NODE)' ]; then \
	  printf 'usage: NODE is required, e.g. make verify NODE=<node>\n' >&2; \
	  exit 64; \
	fi

install: node
	@$(BOOTSTRAP) install '$(NODE)'

upgrade: node
	@$(BOOTSTRAP) upgrade '$(NODE)'

verify: node
	@$(BOOTSTRAP) verify '$(NODE)'

recon: node
	@$(BOOTSTRAP) recon '$(NODE)'
