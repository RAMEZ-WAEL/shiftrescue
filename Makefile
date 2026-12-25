PYTHON ?= python3
STACK = $(PYTHON) -uB tools/stack.py

.PHONY: help doctor demo incident shop credentials stop lint unit test browser verify benchmark scale upgrade package rehearse

help:
	@echo "doctor demo incident shop credentials stop | lint unit test browser verify benchmark scale upgrade | package rehearse"

doctor demo incident shop credentials stop lint unit test browser verify benchmark scale upgrade package rehearse:
	@$(STACK) $@
