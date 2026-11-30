import pytest

from app import create_app


@pytest.fixture
def app():
    # create_app("testing") refuză orice altă bază decât aprovizionare_test.
    return create_app("testing")


@pytest.fixture
def client(app):
    return app.test_client()
