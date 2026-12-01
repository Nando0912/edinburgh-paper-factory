"""Pins the paper-orchestra seam: fails loudly if upstream renames an agent or a parameter."""

import inspect
import os

import pytest

from app import config, orchestrator

pytestmark = pytest.mark.skipif(
    not (config.vendor_dir() / "methods" / "agents").is_dir(),
    reason="paper-orchestra not vendored (run install.sh)",
)


def test_vendor_agents_importable():
    assert orchestrator.check_vendor() == []


@pytest.mark.parametrize(
    ("module", "cls", "init_params", "run_params"),
    [
        ("methods.agents.outline_agent", "OutlineAgent", {"model_name", "cutoff_date"},
         {"idea_file", "experimental_log_file", "latex_template_file", "conference_guidelines_file",
          "output_filepath"}),
        ("methods.agents.literature_review_agent", "HybridLiteratureAgent",
         {"idea_path", "experimental_log_path", "latex_template_path", "conference_guidelines_path",
          "output_dir", "model_name", "max_workers"}, {"outline_path", "cutoff_date"}),
        ("methods.agents.plotting_agent", "PlottingAgent", {"model_name", "max_critic_rounds"},
         {"outline_json_path", "raw_materials_dir", "output_filepath"}),
        ("methods.agents.section_writing_agent", "SectionWritingAgent",
         {"outline_path", "template_path", "idea_path", "experimental_log_path", "citation_map_path",
          "figures_info_path", "guidelines_path", "model_name"}, {"output_path"}),
        ("methods.agents.content_refinement_agent", "ContentRefinementAgent",
         {"experimental_log_path", "citation_map_path", "guidelines_path", "model_name",
          "max_reflections", "work_dir"}, {"texfile_path"}),
    ],
)
def test_agent_signatures(module, cls, init_params, run_params):
    import importlib

    klass = getattr(importlib.import_module(module), cls)
    assert init_params <= set(inspect.signature(klass.__init__).parameters)
    assert run_params <= set(inspect.signature(klass.run).parameters)


def test_openai_sdk_reads_elm_base_url(monkeypatch):
    from openai import OpenAI

    monkeypatch.setitem(os.environ, "OPENAI_BASE_URL", "https://elm.example/v1")
    assert str(OpenAI(api_key="x").base_url).startswith("https://elm.example/v1")
