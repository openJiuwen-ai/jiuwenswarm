# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import platform

from jiuwenswarm.telemetry import span_identity as si


class _FakeSpan:
    def __init__(self, attributes=None):
        self.attributes = dict(attributes or {})
        self.set_calls = []

    def set_attribute(self, key, value):
        self.set_calls.append((key, value))
        self.attributes[key] = value


class _FakeProvider:
    def __init__(self):
        self.processors = []

    def add_span_processor(self, processor):
        self.processors.append(processor)


def _clear_version_env(monkeypatch):
    monkeypatch.delenv('OTEL_CLAW_VERSION', raising=False)
    monkeypatch.delenv('OTEL_RESOURCE_ATTRIBUTES', raising=False)
    monkeypatch.delenv('OFFICE_CLAW_VERSION', raising=False)
    monkeypatch.delenv('agentarts_agentops_otel_agent_apm_enable', raising=False)
    monkeypatch.delenv('agentarts_agentops_otel_agent_aom_enable', raising=False)


def test_claw_version_resolution_order(monkeypatch):
    _clear_version_env(monkeypatch)

    # Nothing set → attribute absent, not an empty string.
    assert 'claw_version' not in si.resolve_identity_span_attributes()

    monkeypatch.setenv('OFFICE_CLAW_VERSION', '0.1.0-fallback')
    assert si.resolve_identity_span_attributes()['claw_version'] == '0.1.0-fallback'

    # relay-claw injects claw_version into OTEL_RESOURCE_ATTRIBUTES (URL-encoded).
    monkeypatch.setenv('OTEL_RESOURCE_ATTRIBUTES', 'service.name=x,claw_version=1.6.0%20beta')
    assert si.resolve_identity_span_attributes()['claw_version'] == '1.6.0 beta'

    # Explicit sidecar env wins over both resource attributes and fallback.
    monkeypatch.setenv('OTEL_CLAW_VERSION', '1.6.1-probe')
    assert si.resolve_identity_span_attributes()['claw_version'] == '1.6.1-probe'


def test_os_attributes_are_always_present():
    attributes = si.resolve_identity_span_attributes()
    assert attributes['os.type'] == platform.system().lower()
    assert attributes['os.version']


def test_probe_distro_only_reported_when_probe_enabled(monkeypatch):
    _clear_version_env(monkeypatch)

    assert 'telemetry.distro.name' not in si.resolve_identity_span_attributes()

    monkeypatch.setenv('agentarts_agentops_otel_agent_apm_enable', 'true')
    monkeypatch.setattr(si.metadata, 'version', lambda name: '0.60b1.post1')
    attributes = si.resolve_identity_span_attributes()
    assert attributes['telemetry.distro.name'] == si.PROBE_DISTRO_PACKAGE
    assert attributes['telemetry.distro.version'] == '0.60b1.post1'

    def _missing(name):
        raise si.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(si.metadata, 'version', _missing)
    assert 'telemetry.distro.name' not in si.resolve_identity_span_attributes()


def test_processor_preserves_existing_and_stamps_missing(monkeypatch):
    _clear_version_env(monkeypatch)
    monkeypatch.setenv('OFFICE_CLAW_VERSION', '1.7.0')

    processor = si.IdentityEnrichmentSpanProcessor()
    span = _FakeSpan({'claw_version': '1.0.0-preset'})
    processor.on_start(span, None)
    assert span.attributes['claw_version'] == '1.0.0-preset'
    assert span.attributes['os.type'] == platform.system().lower()
    # Only the missing keys are written; the preset value is never overwritten.
    assert all(key != 'claw_version' for key, _ in span.set_calls)

    assert processor.force_flush(0) is True
    processor.shutdown()
    processor.on_end(_FakeSpan())


def test_install_is_idempotent_per_provider():
    provider = _FakeProvider()
    assert si.install_identity_span_processor(provider) is True
    assert si.install_identity_span_processor(provider) is True
    assert len(provider.processors) == 1

    # A fresh provider (telemetry restart) registers its own processor.
    other = _FakeProvider()
    assert si.install_identity_span_processor(other) is True
    assert len(other.processors) == 1

    assert si.install_identity_span_processor(None) is False
    assert si.install_identity_span_processor(object()) is False
