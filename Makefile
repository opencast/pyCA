all: lint test

export DOCKER_BUILDKIT=1

lint:
	@flake8 $$(find pyca tests -name '*.py') ui-tests
	@bandit -s B404,B602,B603 -r pyca
	@npm run eslint

test:
	@coverage run --source=pyca --omit='*.html' -m unittest discover -s tests

ui-test:
	@python -m unittest discover -s ui-tests

pypi: clean
	@python -m build --sdist
	@printf "\nUpload to PyPI with \"twine upload dist/pyca-*.tar.gz\"\n"

docker:
	@docker build -t quay.io/opencast/pyca .

clean:
	@rm -rf build dist *.egg-info
	@rm -rf node_modules

PHONY: all lint test ui-test pypi docker clean
