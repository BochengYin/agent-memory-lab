"""Read only frozen public task metadata using the control-plane interpreter."""
import importlib.util

spec = importlib.util.spec_from_file_location("new_five_task_metadata", "/opt/probe-python39/lib/python3.9/site-packages/rsi_five_native.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
metadata = module.registered_pytest_metadata()
executable = metadata["python_executable"]
if executable not in ("/usr/local/bin/python3.8", "/usr/local/bin/python3.9"):
    raise ValueError("public task interpreter is outside the finite image contract")
print(executable)
