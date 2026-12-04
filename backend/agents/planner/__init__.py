"""TestSphere-AI — Test Planner subpackage."""

from agents.planner.planner import (
    LLMTestPlanner,
    TestPlannerAgent,
)

# Test Prioritization
from agents.planner.prioritization import (
    PrioritizationResult,
    TestPrioritizer,
    add_test_reasoning,
)
from agents.planner.schemas import (
    ApplicationContext,
    Assertion,
    ElementContext,
    PageContext,
    PageInfo,
    TestCase,
    TestPlan,
    TestStep,
)
from agents.planner.structured_output import (
    StructuredOutputError,
    StructuredOutputProcessor,
)
from agents.planner.validation import (
    TestPlanValidationError,
    detect_duplicate_test_cases,
    validate_application_context,
    validate_assertion,
    validate_element_references,
    validate_test_case,
    validate_test_plan,
    validate_test_step,
)

__all__ = [
    # Agent classes
    "TestPlannerAgent",
    "LLMTestPlanner",
    # Structured LLM output
    "StructuredOutputProcessor",
    "StructuredOutputError",
    # Prioritization
    "TestPrioritizer",
    "PrioritizationResult",
    "add_test_reasoning",
    # Input schemas
    "ApplicationContext",
    "PageContext",
    "PageInfo",
    "ElementContext",
    # Output schemas
    "TestCase",
    "TestStep",
    "Assertion",
    "TestPlan",
    # Validation
    "TestPlanValidationError",
    "validate_test_step",
    "validate_test_case",
    "validate_test_plan",
    "validate_application_context",
    "validate_assertion",
    "validate_element_references",
    "detect_duplicate_test_cases",
]
