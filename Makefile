PYTHON ?= python3

.DEFAULT_GOAL := help
.PHONY: help run test deb deb-install deb-remove clean

help: ## Show this list
	@awk 'BEGIN {FS = ":.*## "} /^[a-z-]+:.*## / {printf "  make %-12s %s\n", $$1, $$2}' Makefile

run: ## Run from this folder
	./linux-app-installer

test: ## Unit tests; nothing is installed on this system
	$(PYTHON) -B -m unittest discover -s tests -t .

deb: ## Build the .deb in dist/
	packaging/deb/build.sh

deb-install: deb ## Build and install it (asks for your password)
	sudo apt install -y --reinstall ./dist/linux-app-installer_*_all.deb

deb-remove: ## Remove it
	sudo apt remove -y linux-app-installer

clean: ## Delete build output
	rm -rf dist
