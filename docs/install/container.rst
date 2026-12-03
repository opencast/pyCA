Install PyCA via Container
==========================

PyCA container images are built automatically for each release and for changes on the main branch.
This can be used to easily deploy pyCA e.g. for capturing network streams.
The images are published for ``amd64`` and ``arm64`` as
`ghcr.io/opencast/pyca <https://github.com/opencast/pyCA/pkgs/container/pyca>`_.


Image Tags
----------

``latest``
    The newest release.
``4``, ``4.6``, ``v4.6``
    A specific release, or the newest release of a major version.
``main``
    The current state of the main branch. Use this for testing only.
``sha-<commit>``
    The image built from a specific commit.

Older images up to version 4.5 can still be found at ``quay.io/opencast/pyca``,
but they are no longer updated.


Compose Files
-------------

Compose files to easily run pyCA containers can be found in ``init/container/``.
For a simple example, run::

    cp etc/pyca.conf init/container/pyca.conf
    sed -i "s|#name .*|name = pyca-container|g" init/container/pyca.conf
    docker compose -f init/container/docker-compose.sqlite.yml up

More details can be found in the `container readme file <../../init/container/README.rst>`_.
