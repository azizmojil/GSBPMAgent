import atexit
import json
import sqlite3
from typing import Any, TypedDict

from django.conf import settings
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from .catalog import GSBPMCatalog, tokens
from .observability import logger, observe
from .privacy import redact
from .providers import configured_provider


class SwarmState(TypedDict, total=False):
    event: dict[str, Any]
    normalized_text: str
    safe_payload: dict[str, Any]
    phase: dict[str, Any]
    subprocess: dict[str, Any]
    activity: dict[str, Any]
    evidence: list[str]
    confidence: float
    assessment: dict[str, Any]
    review_required: bool
    result: dict[str, Any]


HIGH_IMPACT_TERMS = {"approve", "delete", "destroy", "publish", "release"}
ASSESSMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict_of_relevance": {"enum": ["Highly Relevant", "Partially Relevant", "Irrelevant"]},
        "adherence_status": {"enum": ["adherent", "partial", "non_adherent"]},
        "reasoning": {"type": "string"},
        "detected_gaps": {"type": "array", "items": {"type": "string"}},
        "recommended_actions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict_of_relevance", "adherence_status", "reasoning", "detected_gaps", "recommended_actions"],
}


class GSBPMSwarm:
    def __init__(self, catalog=None, provider=None, checkpointer=None):
        self.catalog = catalog or GSBPMCatalog(settings.GSBPM_REFERENCE_PATH)
        self.provider = provider if provider is not None else configured_provider()
        self._connection = None
        if checkpointer is None:
            self._connection = sqlite3.connect(settings.GSBPM_CHECKPOINT_PATH, check_same_thread=False)
            checkpointer = SqliteSaver(self._connection)
            checkpointer.setup()
            atexit.register(self._connection.close)
        self.graph = self._build_graph().compile(checkpointer=checkpointer)

    def _run(self, name, state, operation):
        correlation_id = state["event"].get("correlation", {}).get("correlation_id", "")
        with observe(name, correlation_id):
            return operation()

    def normalize(self, state):
        def operation():
            event = state["event"]
            safe_payload = redact(event["payload"])
            actor = redact(event["actor"])
            normalized = " ".join(
                (event["action"], json.dumps(safe_payload, sort_keys=True), json.dumps(actor))
            )
            return {"normalized_text": normalized, "safe_payload": safe_payload}
        return self._run("normalize", state, operation)

    def classify_phase(self, state):
        def operation():
            match = self.catalog.phase(state["normalized_text"])
            return {"phase": match.item, "confidence": match.confidence, "evidence": match.evidence}
        return self._run("phase_classifier", state, operation)

    def make_phase_agent(self, phase_id: str, phase_name: str, phase_description: str):
        def agent_node(state):
            def operation():
                # 1. Subprocess classification
                sub_match = self.catalog.subprocess(state["phase"], state["normalized_text"])
                subprocess = sub_match.item
                
                # 2. Activity classification
                act_match = self.catalog.activity(subprocess, state["normalized_text"])
                activity = act_match.item
                
                confidence = min(state["confidence"], sub_match.confidence, act_match.confidence)
                evidence = sorted(set(state["evidence"] + sub_match.evidence + act_match.evidence))
                
                # 3. Agent-specific Evaluation
                prompt = [{
                    "role": "user",
                    "content": json.dumps({
                        "event": {"action": state["event"]["action"], "payload": state["safe_payload"]},
                        "gsbpm_activity": activity,
                        "task": f"Assess adherence strictly using only supplied evidence. Provide a VERDICT OF RELEVANCE indicating if this event authentically aligns with {phase_name}: {phase_description}",
                    }),
                }]
                if self.provider:
                    assessment = self.provider.generate_json(prompt, ASSESSMENT_SCHEMA)
                    usage = getattr(self.provider, "last_usage", {"input_tokens": 0, "output_tokens": 0})
                    logger.info(
                        "model_usage correlation_id=%s input_tokens=%d output_tokens=%d phase_agent=%s",
                        state["event"].get("correlation", {}).get("correlation_id", ""),
                        usage.get("input_tokens", 0),
                        usage.get("output_tokens", 0),
                        phase_id
                    )
                else:
                    has_evidence = bool(state["safe_payload"])
                    assessment = {
                        "verdict_of_relevance": "Highly Relevant" if has_evidence else "Irrelevant",
                        "adherence_status": "adherent" if has_evidence else "partial",
                        "reasoning": (
                            f"[{phase_name} Expert Review]: Event supplies evidence consistent with the selected activity."
                            if has_evidence else f"[{phase_name} Expert Review]: No payload evidence to verify adherence."
                        ),
                        "detected_gaps": [] if has_evidence else ["No supporting payload evidence was supplied."],
                        "recommended_actions": [] if has_evidence else ["Attach evidence of the completed work."],
                    }
                return {
                    "subprocess": subprocess,
                    "activity": activity,
                    "confidence": confidence,
                    "evidence": evidence,
                    "assessment": assessment
                }
            return self._run(f"phase_{phase_id}_agent", state, operation)
        return agent_node

    def validate(self, state):
        def operation():
            action_tokens = tokens(state["event"]["action"])
            review = (
                state["confidence"] < settings.GSBPM_CONFIDENCE_THRESHOLD
                or bool(action_tokens & HIGH_IMPACT_TERMS)
            )
            return {"review_required": review}
        return self._run("confidence_validator", state, operation)

    @staticmethod
    def review(state):
        assessment = dict(state["assessment"])
        assessment["adherence_status"] = "needs_human_review"
        assessment["recommended_actions"] = assessment["recommended_actions"] + [
            "Route this event to an authorized GSBPM reviewer."
        ]
        return {"assessment": assessment}

    @staticmethod
    def format_result(state):
        logger.info(
            "classification_complete phase_id=%s subprocess_id=%s activity_id=%s confidence=%.3f",
            state["phase"]["phase_id"],
            state["subprocess"]["sub_process_id"],
            state["activity"]["id"],
            state["confidence"],
        )
        return {"result": {
            "phase": {"id": state["phase"]["phase_id"], "name": state["phase"]["phase_name"]},
            "subprocess": {
                "id": state["subprocess"]["sub_process_id"],
                "name": state["subprocess"]["sub_process_name"],
            },
            "activity": {"id": state["activity"]["id"], "name": state["activity"]["name"]},
            "verdict_of_relevance": state["assessment"].get("verdict_of_relevance", "N/A"),
            "adherence_status": state["assessment"]["adherence_status"],
            "reasoning": state["assessment"]["reasoning"],
            "evidence": state["evidence"],
            "confidence": state["confidence"],
            "detected_gaps": state["assessment"]["detected_gaps"],
            "recommended_actions": state["assessment"]["recommended_actions"],
            "review_required": state["review_required"],
        }}

    @staticmethod
    def review_route(state):
        return "review" if state["review_required"] else "format"

    @staticmethod
    def _route_phase(state):
        if state.get("confidence", 1.0) < 0.1:
            return "handle_irrelevant"
            
        phase_id = str(state["phase"].get("phase_id", "1"))
        # Ensure it maps to one of the 8 phase agents, fallback to 1 if not
        if phase_id in [str(i) for i in range(1, 9)]:
            return f"phase_{phase_id}_agent"
        return "phase_1_agent"

    def handle_irrelevant(self, state):
        correlation_id = state.get("event", {}).get("correlation", {}).get("correlation_id", "")
        with observe("handle_irrelevant", correlation_id) as span:
            logger.info("Event classified as totally irrelevant to GSBPM.")
            return {
                "assessment": {
                    "verdict_of_relevance": "Irrelevant",
                    "adherence_status": "non_adherent",
                    "reasoning": "This event was determined to be completely irrelevant to the GSBPM framework based on its context.",
                    "detected_gaps": ["Irrelevant payload"],
                    "recommended_actions": ["Provide an event payload related to GSBPM processes."]
                },
                "subprocess": {"sub_process_id": "N/A", "sub_process_name": "N/A"},
                "activity": {"id": "N/A", "name": "N/A"},
                "evidence": ["None"],
                "review_required": False
            }

    def _build_graph(self):
        graph = StateGraph(SwarmState)
        graph.add_node("normalize", self.normalize)
        graph.add_node("classify_phase", self.classify_phase)
        
        # 8 Specialized Phase Agents (Middle Ground)
        phases = [
            ("1", "Specify Needs", "Identify and confirm statistical needs, establish objectives."),
            ("2", "Design", "Design concepts, methodology, and operational frames."),
            ("3", "Build", "Build and test production systems and workflows."),
            ("4", "Collect", "Gather data and load it into the system."),
            ("5", "Process", "Clean, classify, integrate, and derive data."),
            ("6", "Analyse", "Prepare draft outputs and apply disclosure control."),
            ("7", "Disseminate", "Format and release statistical products."),
            ("8", "Evaluate", "Evaluate the success of a statistical process.")
        ]
        
        for pid, pname, pdesc in phases:
            graph.add_node(f"phase_{pid}_agent", self.make_phase_agent(pid, pname, pdesc))
            
        graph.add_node("handle_irrelevant", self.handle_irrelevant)
        graph.add_node("validate", self.validate)
        graph.add_node("review", self.review)
        graph.add_node("format", self.format_result)
        
        # Vertical start
        graph.add_edge(START, "normalize")
        graph.add_edge("normalize", "classify_phase")
        
        # Horizontal fan-out to 8 agents + irrelevant handler
        agent_nodes = {f"phase_{pid}_agent": f"phase_{pid}_agent" for pid, _, _ in phases}
        agent_nodes["handle_irrelevant"] = "handle_irrelevant"
        graph.add_conditional_edges("classify_phase", self._route_phase, agent_nodes)
        
        # Horizontal fan-in back to vertical common pipeline
        for pid, _, _ in phases:
            graph.add_edge(f"phase_{pid}_agent", "validate")
            
        # Irrelevant events skip validation/review and go straight to format
        graph.add_edge("handle_irrelevant", "format")
            
        graph.add_conditional_edges("validate", self.review_route, {"review": "review", "format": "format"})
        graph.add_edge("review", "format")
        graph.add_edge("format", END)
        return graph

    def invoke(self, event):
        correlation = event.get("correlation", {})
        thread_id = f"{event['tenant_id']}:{event['event_id']}"
        return self.graph.invoke(
            {"event": event},
            config={"configurable": {"thread_id": thread_id}, "metadata": correlation},
        )["result"]
