# Upload to PyPI

The `Makefile` includes a `pypi` target which builds a clean PyCA package.

So you can simply call

```bash
% make pypi
```

to build a clean package.

The built package should be found under `dist` and can be uploaded to [PyPI], e.g. with [Twine].

For a more detailed explanation about the whole process, take e.g. a look at [Packaging Python Projects]

[PyPI]: https://pypi.org
[Twine]: https://pypi.org/project/twine/
[Packaging Python Projects]: https://packaging.python.org/tutorials/packaging-projects/
