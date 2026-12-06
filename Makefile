help:  ## Show the commands
	@grep -E "^[a-z-]+:.*## " Makefile | sed -E "s/:.*## /\t/"

install:  ## Install everything (run after every pull that changes uv.lock)
	uv sync --all-packages

lint:  ## Check lint and formatting
	uv run ruff check .
	uv run ruff format --check .

format:  ## Format and auto-fix
	uv run ruff format .
	uv run ruff check --fix .

test:  ## Run all tests
	uv run pytest

new-model:  ## Create a model folder: make new-model NAME=forecast
	uv run python scripts/new_model.py $(NAME)

.PHONY: help install lint format test new-model
