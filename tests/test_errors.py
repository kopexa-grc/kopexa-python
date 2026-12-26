import copy
import pickle

import pytest

import kopexa
from kopexa import errors

ALL = [
    c for c in vars(errors).values() if isinstance(c, type) and issubclass(c, errors.KopexaError)
]


@pytest.mark.parametrize("kind", ALL)
def test_errors_survive_a_job_queue(kind):
    e = kind("message")
    e.confirmed = 200
    if isinstance(e, errors.APIError):
        e.status, e.reason, e.retry_after = 409, "X", 3.0
    for other in (pickle.loads(pickle.dumps(e)), copy.copy(e)):
        assert type(other) is kind
        assert str(other) == "message"
        assert vars(other) == vars(e)


def test_all_are_exported():
    assert {c.__name__ for c in ALL} <= set(kopexa.__all__)


def test_invalid_input_is_a_value_error():
    assert issubclass(kopexa.InvalidInputError, ValueError)
