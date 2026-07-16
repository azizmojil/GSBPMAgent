import json
import os
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'gsbpm_service.settings')

os.environ.setdefault('GSBPM_LLM_BACKEND', 'llama-cpp')

os.environ.setdefault('GGUF_MODEL_PATH', os.path.join(os.path.dirname(__file__), 'models', 'qwen2.5-1.5b-instruct-q4_k_m.gguf'))

try:
    django.setup()
except Exception as e:
    # If django setup fails, we'll just ignore it if workflow.py doesn't strictly need it at runtime or print warning
    pass

from events.workflow import GSBPMSwarm

def run_tests():
    swarm = GSBPMSwarm()
    
    events = [
      {
        "tenant_id": "GASTAT-001",
        "event_id": "EV-1001",
        "action": "Specify Needs - Identify Demographics Needs",
        "actor": {"id": "USR-442", "name": "Ahmed"},
        "payload": {
          "survey_type": "demographics",
          "demographic_category": "عائلة مكونة من شخص واحد"
        }
      },
      {
        "tenant_id": "GASTAT-001",
        "event_id": "EV-1002",
        "action": "Process - Clean education data",
        "actor": {"id": "USR-551", "name": "Sara"},
        "payload": {
          "education_level": "شخص لا يقرأ ولا يكتب"
        }
      },
      {
        "tenant_id": "GASTAT-002",
        "event_id": "EV-1003",
        "action": "Disseminate - Publish Financial Report",
        "actor": {"id": "USR-881", "name": "Finance System"},
        "payload": {
          "income_source": "عوائد البورصة"
        }
      },
      {
        "tenant_id": "GASTAT-001",
        "event_id": "EV-1004",
        "action": "Design - Design frame and sample for archives",
        "actor": {"id": "USR-202", "name": "Khaled Archiver"},
        "payload": {
          "storage_location_type": "مخزن الملفات القديمة"
        }
      },
      {
        "tenant_id": "GASTAT-003",
        "event_id": "EV-1005",
        "action": "Analyse - Prepare draft outputs for media penetration",
        "actor": {"id": "USR-101", "name": "Mona Researcher"},
        "payload": {
          "indicator_name": "معدل امتلاك شاشات العرض لكل 1000 مواطن"
        }
      }
    ]

    for event in events:
        print(f"\n{'='*50}\nTesting Event: {event['event_id']}")
        try:
            result = swarm.invoke(event)
            print("Classification Output:")
            print(json.dumps(result['result'], indent=2, ensure_ascii=False))
            print("\nTerm Issues:")
            print(json.dumps(result['term_issues'], indent=2, ensure_ascii=False))
        except Exception as e:
            print(f"Failed to process event: {e}")

if __name__ == "__main__":
    run_tests()
