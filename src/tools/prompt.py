"""
Prompt templates for GALFIT and GalfitS analysis using VLLM multimodal models.

This module centralizes all prompt templates used for analyzing galaxy morphology
fitting results from GALFIT (single-band) and GalfitS (multi-band) tools.
"""
import inspect
import sys
from pathlib import Path
from typing import Any
try:
    from ..prompts import prompts
except ImportError as e:
    current_file = Path(__file__).resolve()
    prompts_dir = current_file.parent.parent
    if str(prompts_dir) not in sys.path:
        sys.path.insert(0, str(prompts_dir))
    from prompts import prompts
from mcp.server.fastmcp.prompts import Prompt as MCP_Prompt

CLASSIFICATION_SYSTEM_MESSAGE = prompts.get_classification_system_message()
get_classification_prompt = prompts.get_classification_prompt
RESIDUAL_ANALYSIS_SYSTEM_MESSAGE = prompts.get_residual_analysis_system_message()
get_component_specification_galfit = prompts.get_component_specification_galfit
get_component_specification_galfits = prompts.get_component_specification_galfits
get_phase_visual_extraction = prompts.get_phase_visual_extraction
get_phase_parameter_review = prompts.get_phase_parameter_review
get_phase_expert_reasoning = prompts.get_phase_expert_reasoning
get_phase_decision_output = prompts.get_phase_decision_output
get_round_comparison_prompt = prompts.get_round_comparison_prompt

# Beam Search candidate-generation phases
get_beam_visual_extraction = prompts.get_beam_visual_extraction
get_beam_candidate_generation = prompts.get_beam_candidate_generation



# ── MCP Prompt definitions (exposed for mcp_server.add_prompt) ─────

def _make_prompt(name: str, title: str, description: str, md_file: str) -> MCP_Prompt:
    """Create an MCP Prompt that returns the content of *md_file*."""
    _p = prompts  # capture singleton

    def fn() -> str:
        return _p._read_prompt(md_file)

    return MCP_Prompt(name=name, title=title, description=description, arguments=[], context_kwarg=None, fn=fn)


# Sentinel marking a required prompt argument (no default). Pass it as the
# value in *params*; FastMCP then exposes the argument as required to clients.
_REQUIRED = inspect.Parameter.empty


def _make_templated_prompt(
    name: str,
    title: str,
    description: str,
    md_file: str,
    params: dict[str, Any],
) -> MCP_Prompt:
    """Create an MCP Prompt with user-supplied arguments rendered into *md_file*.

    *params* maps template variable names to their default values.
    e.g. ``{"galaxy_list": ""}`` means the prompt accepts a ``galaxy_list``
    argument with default ``""`` (optional).

    To declare a **required** argument (no default), use the ``_REQUIRED``
    sentinel as the value, e.g. ``{"feedme": _REQUIRED}``.

    In the markdown file use ``{galaxy_list}`` (single braces) — the
    standard ``str.format()`` syntax.
    """
    _p = prompts

    # Build a function whose signature declares every key in *params*.
    # We use ``exec`` so that the parameter names become real keyword
    # arguments that FastMCP can auto-discover.
    param_defaults = tuple(params.values())
    param_names = tuple(params.keys())

    # fn body template — uses closures for _p, md_file, param_names
    def _render(*args, **kwargs):
        # Map positional args to their names
        for i, val in enumerate(args):
            if i < len(param_names):
                kwargs.setdefault(param_names[i], val)
        # Fill missing keys with their defaults (skip required ones —
        # FastMCP enforces their presence before this is called).
        for pn, default_val in zip(param_names, param_defaults):
            if default_val is _REQUIRED:
                continue
            kwargs.setdefault(pn, default_val)
        return _p._read_prompt_and_render(md_file, **kwargs)

    # Dynamically create a function with the correct signature.
    sig_params = []
    for n, d in zip(param_names, param_defaults):
        if d is _REQUIRED:
            sig_params.append(inspect.Parameter(n, inspect.Parameter.KEYWORD_ONLY))
        else:
            sig_params.append(inspect.Parameter(n, inspect.Parameter.KEYWORD_ONLY, default=d))
    _render.__signature__ = inspect.Signature(sig_params)
    _render.__name__ = name
    _render.__qualname__ = name

    return MCP_Prompt.from_function(fn=_render, name=name, title=title, description=description)


workflow_galfit = _make_templated_prompt(
    name="workflow_galfit",
    title="GALFIT Workflow",
    description=(
        "Single-band galaxy morphology fitting workflow: "
        "`workflow_galfit <feedme_file> [candidate_generator=vlm|mcts] "
        "[n_max=<fits>] [stagnation_max=<rounds>] "
        "[forbid_structures=<list>]` — candidate_generator "
        "selects the candidate source (default vlm = VLM surveyor, costs "
        "tokens; mcts = token-free scripted enumerator + PUCT), n_max sets "
        "the fit budget (default 7), stagnation_max the early-stop "
        "threshold (default 3; raise it for long vlm runs, ignored under "
        "mcts), forbid_structures the run-level companion policy (empty = "
        "the non-expert default: companions admitted under the outer-only "
        "guard — blob centre outside the disk/singlesersic 1·Re ellipse "
        "(2026-12-10 revision, was 2·Re), "
        "enforced at candidate and record time; 'none' = fully open; "
        "otherwise comma-separated slot names to FORBID, registered via "
        "beam_set_constraint right after beam_init)."
    ),
    md_file="workflow_galfit.md",
    params={"argument": _REQUIRED,
            "candidate_generator": "",
            "n_max": 0,
            "stagnation_max": 0,
            "forbid_structures": ""},
)

workflow_galfits = _make_templated_prompt(
    name="workflow_galfits",
    title="GalfitS Workflow",
    description=(
        "Multi-band galaxy morphology fitting workflow with "
        "three-phase diagnosis logic and SED modelling. "
        "`workflow_galfits <lyric_file> [candidate_generator=vlm|mcts] "
        "[n_max=<fits>] [stagnation_max=<rounds>]` — candidate_generator "
        "selects the candidate source (default vlm = VLM surveyor, costs "
        "tokens; mcts = token-free scripted enumerator + PUCT), n_max sets "
        "the fit budget (default 7), stagnation_max the early-stop "
        "threshold (default 3; raise it for long vlm runs, ignored under "
        "mcts)."
    ),
    md_file="workflow_galfits.md",
    params={"argument": _REQUIRED,
            "candidate_generator": "",
            "n_max": 0,
            "stagnation_max": 0},
)

workflow_galfit_s1 = _make_templated_prompt(
    name="workflow_galfit_s1",
    title="GALFIT S1 Workflow (Expert-Guided)",
    description=(
        "Expert-guided single-band galaxy morphology fitting workflow. "
        "Receives an expert-specified component composition and incrementally "
        "builds the model from a single component up to the target set. "
        "Usage: `workflow_galfit_s1 <feedme_file> <expert_components>`"
    ),
    md_file="workflow_galfit_s1.md",
    params={"argument": _REQUIRED, "expert_components": _REQUIRED},
)
