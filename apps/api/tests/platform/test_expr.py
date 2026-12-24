"""The workflow expression language: arbitrary input is data, never code."""

from __future__ import annotations

import builtins

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from koshai.modules.platform import expr

CONTEXT = {"event": {"type": "ledger.entry_posted", "payload": {"total_minor": 6_000_000, "source_type": "bill",
                                                              "tags": ["a", "b"]}},
           "steps": {"check": {"status": "succeeded", "output": {"result": True}}}}

_ALPHABET = st.sampled_from(list("abcdefghijklmnopqrstuvwxyz_.()[]{}\"'=!<>,0123456789 -+*/%|&^~@#$\\\n\t:;?`")
                            + ["event", "steps", "payload", " and ", " or ", "not ", " in ", "true", "false", "null",
                               "__import__", "__class__", "lambda", "os.system", "{{", "}}", "eval", "exec"])
EXPRESSIONS = st.lists(_ALPHABET, max_size=60).map("".join) | st.text(max_size=300)


class CodeExecuted(AssertionError):
    pass


def guarded(fn, *args):
    """Call ``fn`` with eval/exec/compile booby-trapped; restore them before anything else runs."""
    calls: list[str] = []
    saved = {name: getattr(builtins, name) for name in ("eval", "exec", "compile")}

    def trap(name):
        def boom(*_a, **_k):
            calls.append(name)
            raise CodeExecuted(name)
        return boom

    for name in saved:
        setattr(builtins, name, trap(name))
    try:
        return fn(*args), None
    except Exception as exc:
        return None, exc
    finally:
        for name, original in saved.items():
            setattr(builtins, name, original)
        assert not calls, f"the expression language reached {calls}"


@settings(max_examples=400, deadline=None)
@given(source=EXPRESSIONS)
def test_arbitrary_expressions_only_ever_raise_the_modules_own_error(source: str) -> None:
    node, error = guarded(expr.parse, source)
    if error is not None:
        assert isinstance(error, expr.ExprError), repr(error)
        return
    assert isinstance(node, tuple)
    value, error = guarded(expr.evaluate, node, CONTEXT)
    if error is not None:
        assert isinstance(error, expr.ExprError), repr(error)
        return
    assert value is None or isinstance(value, bool | int | str | list | dict) or value.__class__.__name__ == "Decimal"
    assert isinstance(expr.truthy(source, CONTEXT), bool)


@settings(max_examples=300, deadline=None)
@given(source=EXPRESSIONS)
def test_arbitrary_templates_only_ever_raise_the_modules_own_error(source: str) -> None:
    rendered, error = guarded(expr.render_text, source, CONTEXT)
    if error is not None:
        assert isinstance(error, expr.ExprError), repr(error)
        return
    assert rendered is None or isinstance(rendered, str | int | bool) or rendered.__class__.__name__ == "Decimal"


@pytest.mark.adversarial
@pytest.mark.parametrize("source", [
    "__import__('os').system('id')",
    "event.__class__",
    "event.payload.__dict__",
    "event.payload.total_minor.__class__.__mro__",
    "().__class__.__bases__[0].__subclasses__()",
    "open('/etc/passwd')",
    "eval('1')",
    "event.payload.items()",
    "lambda: 1",
    "event.payload.x if true else false",
    "1 + 1 == 2",
    "event['payload']",
    "os.environ",
    "steps.check.output.result == true; import os",
    "(" * 40 + "true" + ")" * 40,
    "not " * 40 + "true",
    " or ".join(["true"] * 300),
    "x" * 5000,
    "event.payload.total_minor > 99999999999999999999999",
    "[" + ",".join(["1"] * 80) + "]",
    "'" + "a" * 500 + "'",
    "event.a.b.c.d.e.f.g.h.i",
    "event.payload.total_minor > `id`",
])
def test_injection_attempts_are_rejected(source: str) -> None:
    _, error = guarded(expr.parse, source)
    assert isinstance(error, expr.ExprError), repr(error)


@pytest.mark.adversarial
@pytest.mark.parametrize("template", [
    "{{ __import__('os') }}", "{{ event.__class__ }}", "{{ event.payload.total_minor | eval }}",
    "{{ config.secret }}", "{{ event.payload.x }", "{{ event.payload.x | upper | lower }}", "{{ event.payload.x() }}",
    "{{" * 30, "{{ event.payload.a }}" * 25, "x" * 5000,
])
def test_template_injection_is_rejected(template: str) -> None:
    _, error = guarded(expr.parse_template, template)
    assert isinstance(error, expr.ExprError), repr(error)


def test_the_language_does_what_it_says() -> None:
    assert expr.truthy('event.payload.total_minor > 5000000 and event.payload.source_type == "bill"', CONTEXT)
    assert expr.truthy("steps.check.output.result == true", CONTEXT)
    assert not expr.truthy("event.payload.missing > 1", CONTEXT)  # missing → null → comparison simply false
    assert expr.truthy('"a" in event.payload.tags and not ("z" in event.payload.tags)', CONTEXT)
    assert expr.render_text("Bill of {{ event.payload.total_minor | inr }}", CONTEXT) == "Bill of ₹60,000.00"
    assert expr.render_text("{{ event.payload.total_minor }}", CONTEXT) == 6_000_000  # single slot keeps its type
    # Substituted values are never re-scanned for template syntax.
    hostile = {"event": {"payload": {"name": "{{ event.payload.secret }}", "secret": "s3cret"}}}
    assert expr.render_text("Hi {{ event.payload.name }}", hostile) == "Hi {{ event.payload.secret }}"
    assert expr.render_text("{% for x in y %}", CONTEXT) == "{% for x in y %}"  # other syntaxes are plain text
