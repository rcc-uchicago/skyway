# Copyright (c) 2019-2026 The University of Chicago.
# Part of skyway, released under the BSD 3-Clause License.

# Check that the Vertex AI SDKs in the image work with the VM's credentials
import importlib.metadata as md
for pkg in ['google-genai', 'google-auth', 'google-cloud-aiplatform', 'google-cloud-storage']:
    try:
        print(f'{pkg:24s}: {md.version(pkg)}')
    except md.PackageNotFoundError:
        print(f'{pkg:24s}: not installed')

from google import genai
from google.genai import types
client = genai.Client(vertexai=True, project="project-19299", location="us-central1")
r = client.models.generate_content(model="gemini-2.5-flash",
                                   contents="Reply with exactly: hello from skyway",
                                   config=types.GenerateContentConfig(max_output_tokens=200))
print('gemini reply            :', r.text)
print('usage                   :', r.usage_metadata.total_token_count, 'tokens')
