from django.core.management.base import BaseCommand
from events.workflow import GSBPMSwarm

class Command(BaseCommand):
    help = 'Generates a Mermaid PNG image of the GSBPMSwarm graph and saves it to the workspace.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--output',
            type=str,
            default='gsbpm_architecture.png',
            help='The output filename for the generated PNG.'
        )

    def handle(self, *args, **kwargs):
        output_file = kwargs['output']
        self.stdout.write(self.style.NOTICE('Initializing GSBPMSwarm...'))
        try:
            swarm = GSBPMSwarm()
            self.stdout.write(self.style.NOTICE('Generating mermaid PNG graph...'))
            img_bytes = swarm.graph.get_graph().draw_mermaid_png()
            
            with open(output_file, "wb") as f:
                f.write(img_bytes)
                
            self.stdout.write(self.style.SUCCESS(f'Successfully saved graph image to {output_file}'))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f'Failed to generate graph: {e}'))
