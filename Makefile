PYTHON ?= python3
STACK = $(PYTHON) -B tools/stack.py

.PHONY: help doctor demo incident credentials stop lint unit test browser verify benchmark package rehearse

help:
	@echo "doctor demo incident credentials stop | lint unit test browser verify benchmark | package rehearse"

doctor demo incident credentials stop lint unit test browser verify benchmark package rehearse:
	@$(STACK) $@
