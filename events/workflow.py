import atexit
import json
import os
import re
import sqlite3
from typing import Any, TypedDict

from django.conf import settings
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from .catalog import GSBPMCatalog, tokens
from .observability import logger, observe
from .privacy import redact
from .providers import configured_provider


TERM_ISSUE_SCHEMA = {
    "type": "object",
    "properties": {
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "found_term": {"type": "string"},
                    "suggested_standard_term": {"type": "string"},
                    "context": {"type": "string"}
                },
                "required": ["found_term", "suggested_standard_term", "context"]
            }
        }
    },
    "required": ["issues"]
}

class TermCheckerAgent:
    def __init__(self, glossary_path: str = None, provider=None):
        if glossary_path is None:
            glossary_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "QAFrameworks", "statistical_terminology.json")
        self.glossary_path = glossary_path
        self.standard_terms = {}
        self.provider = provider
        self.load_glossary()

    def load_glossary(self):
        """Load and normalize the glossary terms from the JSON file."""
        if not os.path.exists(self.glossary_path):
            print(f"Warning: Glossary file {self.glossary_path} not found.")
            return

        with open(self.glossary_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            
        # Normalize terms by lowercasing English and stripping whitespaces
        for item in data:
            ar_term = item.get("term_ar", "").strip()
            en_term = item.get("term_en", "").strip()
            if ar_term:
                self.standard_terms[ar_term] = item
            if en_term:
                self.standard_terms[en_term.lower()] = item

    def check_text(self, text: str) -> list:
        """
        Check the text for non-standard terms using the LLM provider.
        """
        if not self.provider:
            return []

        # Extract English terms to fit in the context window
        english_terms = [k for k in self.standard_terms.keys() if not any('\u0600' <= c <= '\u06FF' for c in k)]
        
        prompt = [{
            "role": "user",
            "content": (
                "You are a terminology QA agent for a statistical organization. Your job is to identify any non-standard or colloquial English terms used in the provided text. "
                "Compare them against our official statistical glossary. If a non-standard synonym is used, report it and suggest "
                "the closest official term from this list of approved terms:\n"
                f"{', '.join(english_terms)}\n\n"
                f"Text to evaluate:\n{text}"
            )
        }]
        
        try:
            result = self.provider.generate_json(prompt, TERM_ISSUE_SCHEMA)
            return result.get("issues", [])
        except Exception as e:
            print(f"Term check failed: {e}")
            return []

    def normalize_and_extract_pdf(self, pdf_path: str):
        """
        Helper method to extract terms from the Arabic definitions manual PDF
        and save them to the glossary JSON file.
        Requires PyMuPDF (fitz) to be installed.
        """
        try:
            import fitz
        except ImportError:
            print("PyMuPDF (fitz) is not installed. Run 'pip install PyMuPDF'")
            return

        if not os.path.exists(pdf_path):
            print(f"Error: PDF file {pdf_path} not found on disk.")
            return

        doc = fitz.open(pdf_path)
        text = ""
        for page in doc:
            text += page.get_text()

        # Regular expression to match terms in the specific GASTAT PDF format
        # • [Arabic Term] - [English Term]:
        pattern = re.compile(r'•\s*([^-:\n]+?)(?:\s*-\s*([^:\n]+))?:', re.M)
        
        extracted_terms = []
        for match in pattern.finditer(text):
            ar_term = match.group(1).strip()
            en_term = match.group(2).strip() if match.group(2) else ""
            
            start_def = match.end()
            end_def = text.find('المصدر:', start_def)
            next_term = text.find('•', start_def)
            
            if end_def == -1: end_def = len(text)
            if next_term != -1 and next_term < end_def:
                end_def = next_term
                
            definition = text[start_def:end_def].strip()
            
            # Simple validation to avoid junk
            if len(ar_term) > 2 and len(definition) > 5:
                extracted_terms.append({
                    "term_ar": ar_term.replace('\n', ' '),
                    "term_en": en_term.replace('\n', ' '),
                    "definition": definition.replace('\n', ' ')
                })

        with open(self.glossary_path, "w", encoding="utf-8") as f:
            json.dump(extracted_terms, f, ensure_ascii=False, indent=2)
            
        print(f"Extracted {len(extracted_terms)} terms and saved to {self.glossary_path}.")
        self.load_glossary()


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
    term_issues: list[dict[str, Any]]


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
        self.term_checker = TermCheckerAgent(provider=self.provider)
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

    def check_terms(self, state):
        def operation():
            issues = self.term_checker.check_text(state.get("normalized_text", ""))
            return {"term_issues": issues}
        return self._run("term_checker", state, operation)

    def classify_phase(self, state):
        def operation():
            if not self.provider:
                match = self.catalog.phase(state["normalized_text"])
                return {"phase": match.item, "confidence": match.confidence, "evidence": match.evidence}

            phase_descriptions = []
            for p in self.catalog.phases:
                phase_descriptions.append(f"Phase {p['phase_id']} ({p['phase_name']}): {p['description']}")
            
            prompt = [{
                "role": "user",
                "content": (
                    "You are an expert GSBPM router. Analyze the event below and select the most appropriate GSBPM Phase.\n"
                    "If the event does not match any phase or is completely unrelated to statistical processes, return 'Irrelevant'.\n\n"
                    f"Available Phases:\n{chr(10).join(phase_descriptions)}\n\n"
                    f"Event Action & Payload:\n{state['normalized_text']}"
                )
            }]
            
            schema = {
                "type": "object",
                "properties": {
                    "reasoning": {"type": "string"},
                    "phase_id": {"enum": ["1", "2", "3", "4", "5", "6", "7", "8", "Irrelevant"]}
                },
                "required": ["reasoning", "phase_id"]
            }
            
            result = self.provider.generate_json(prompt, schema)
            phase_id = result.get("phase_id", "Irrelevant")
            
            if phase_id == "Irrelevant":
                phase_obj = {"phase_id": "Irrelevant", "phase_name": "Irrelevant"}
            else:
                phase_obj = next((p for p in self.catalog.phases if str(p["phase_id"]) == phase_id), None)
                if not phase_obj:
                    phase_obj = {"phase_id": "Irrelevant", "phase_name": "Irrelevant"}
            
            return {"phase": phase_obj, "confidence": 1.0, "evidence": [result.get("reasoning", "LLM Routed")]}
        return self._run("phase_classifier", state, operation)

    def make_phase_agent(self, phase_id: str, phase_name: str, phase_description: str):
        def agent_node(state):
            def operation():
                phase_obj = state["phase"]
                evidence = state.get("evidence", [])
                
                if self.provider:
                    # 1. LLM Routing for Subprocess & Activity
                    subprocesses_text = []
                    sp_ids = []
                    act_ids = []
                    
                    for sp in phase_obj.get("sub_processes", []):
                        sp_ids.append(str(sp["sub_process_id"]))
                        sp_text = f"Subprocess {sp['sub_process_id']} ({sp['sub_process_name']}):\n"
                        for act in sp.get("activities", []):
                            act_ids.append(str(act["id"]))
                            sp_text += f"  - Activity {act['id']}: {act['name']}\n"
                        subprocesses_text.append(sp_text)
                        
                    sp_prompt = [{
                        "role": "user",
                        "content": (
                            f"You are an expert GSBPM router for Phase {phase_id} ({phase_name}).\n"
                            "Analyze the event below and select the most appropriate Subprocess and Activity from the list.\n\n"
                            f"Available Options:\n{chr(10).join(subprocesses_text)}\n\n"
                            f"Event Action & Payload:\n{state['normalized_text']}"
                        )
                    }]
                    
                    dynamic_activity_schema = {
                        "type": "object",
                        "properties": {
                            "reasoning": {"type": "string"},
                            "subprocess_id": {"enum": sp_ids if sp_ids else ["unknown"]},
                            "activity_id": {"enum": act_ids if act_ids else ["unknown"]}
                        },
                        "required": ["reasoning", "subprocess_id", "activity_id"]
                    }
                    
                    sp_result = self.provider.generate_json(sp_prompt, dynamic_activity_schema)
                    selected_sp_id = sp_result.get("subprocess_id")
                    selected_act_id = sp_result.get("activity_id")
                    evidence.append(sp_result.get("reasoning", "LLM Routed Subprocess"))
                    
                    # Find actual objects
                    subprocess = next((sp for sp in phase_obj.get("sub_processes", []) if str(sp["sub_process_id"]) == selected_sp_id), {"sub_process_id": selected_sp_id, "sub_process_name": "Unknown"})
                    activity = next((act for act in subprocess.get("activities", []) if str(act["id"]) == selected_act_id), {"id": selected_act_id, "name": "Unknown"})
                    confidence = 1.0
                else:
                    sub_match = self.catalog.subprocess(state["phase"], state["normalized_text"])
                    subprocess = sub_match.item
                    act_match = self.catalog.activity(subprocess, state["normalized_text"])
                    activity = act_match.item
                    confidence = min(state["confidence"], sub_match.confidence, act_match.confidence)
                    evidence = sorted(set(state["evidence"] + sub_match.evidence + act_match.evidence))
                
                # 2. Agent-specific Evaluation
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
        if state.get("confidence", 1.0) < settings.GSBPM_CONFIDENCE_THRESHOLD:
            return "handle_irrelevant"
            
        phase_id = str(state["phase"].get("phase_id", "1"))
        if phase_id == "Irrelevant":
            return "handle_irrelevant"
            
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
        graph.add_node("check_terms", self.check_terms)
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
        
        # Parallel branches
        graph.add_edge("normalize", "check_terms")
        graph.add_edge("check_terms", END)
        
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
        final_state = self.graph.invoke(
            {"event": event},
            config={"configurable": {"thread_id": thread_id}, "metadata": correlation},
        )
        return {
            "result": final_state.get("result"),
            "term_issues": final_state.get("term_issues", [])
        }
