from simaptic.server.core.module_context import ModuleContext


class Module:
    @staticmethod
    def generate(context: ModuleContext):
        note = len(context.read_source_bytes("cifix/clean.ps1"))
        return context.finish(" # " + str(note))
