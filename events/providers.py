import json
import os
from abc import ABC, abstractmethod

import requests
import threading


class ModelProvider(ABC):
    last_usage = {"input_tokens": 0, "output_tokens": 0}

    @abstractmethod
    def generate_json(self, messages, schema):
        raise NotImplementedError


class OllamaProvider(ModelProvider):
    def __init__(self):
        self.url = os.environ.get("OLLAMA_URL", "http://localhost:11434")
        self.model = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b")

    def generate_json(self, messages, schema):
        response = requests.post(
            f"{self.url}/api/chat",
            json={"model": self.model, "messages": messages, "format": schema, "stream": False},
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        self.last_usage = {
            "input_tokens": body.get("prompt_eval_count", 0),
            "output_tokens": body.get("eval_count", 0),
        }
        return json.loads(body["message"]["content"])


class LlamaCppProvider(ModelProvider):
    def __init__(self):
        from llama_cpp import Llama
        self.model = Llama(model_path=os.environ["GGUF_MODEL_PATH"], verbose=False, n_gpu_layers=-1, n_ctx=2048)
        self.lock = threading.Lock()

    def generate_json(self, messages, schema):
        with self.lock:
            output = self.model.create_chat_completion(
                messages=messages,
                response_format={
                    "type": "json_object",
                    "schema": schema,
                },
                temperature=0,
                max_tokens=700,
            )
            usage = output.get("usage", {})
            self.last_usage = {
                "input_tokens": usage.get("prompt_tokens", 0),
                "output_tokens": usage.get("completion_tokens", 0),
            }
            text = output["choices"][0]["message"]["content"]
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1:
                text = text[start:end+1]
            return json.loads(text)


class TransformersProvider(ModelProvider):
    def __init__(self):
        from transformers import pipeline
        self.pipeline = pipeline(
            "text-generation",
            model=os.environ.get("TRANSFORMERS_MODEL", "Qwen/Qwen2.5-0.5B-Instruct"),
        )

    def generate_json(self, messages, schema):
        prompt = json.dumps({"messages": messages, "response_schema": schema})
        output = self.pipeline(prompt, max_new_tokens=700, do_sample=False)[0]["generated_text"]
        generated = output[len(prompt):]
        self.last_usage = {
            "input_tokens": len(prompt.split()),
            "output_tokens": len(generated.split()),
        }
        return json.loads(generated)


class GeminiProvider(ModelProvider):
    def __init__(self):
        from google import genai
        from google.genai import types
        self.client = genai.Client()
        self.types = types

    def generate_json(self, messages, schema):
        contents = []
        for msg in messages:
            role = "user" if msg["role"] == "user" else "model"
            contents.append(self.types.Content(role=role, parts=[self.types.Part.from_text(text=msg["content"])]))
            
        # We enforce JSON output matching the schema
        config = self.types.GenerateContentConfig(
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=schema,
        )
        
        response = self.client.models.generate_content(
            model='gemini-2.5-pro',
            contents=contents,
            config=config
        )
        
        usage = response.usage_metadata
        self.last_usage = {
            "input_tokens": getattr(usage, "prompt_token_count", 0),
            "output_tokens": getattr(usage, "candidates_token_count", 0),
        }
        return json.loads(response.text)


def configured_provider():
    backend = os.environ.get("GSBPM_LLM_BACKEND", "").lower()
    providers = {
        "ollama": OllamaProvider,
        "llama-cpp": LlamaCppProvider,
        "transformers": TransformersProvider,
        "gemini": GeminiProvider,
    }
    return providers[backend]() if backend in providers else None
