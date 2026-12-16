# Step: 1 - Create Clients




from oci_genai_auth import OciSessionAuth
from openai import OpenAI
import httpx
import os


region = os.environ.get("OCI_REGION", "us-phoenix-1")
dp_endpoint = f"https://inference.generativeai.{region}.oci.oraclecloud.com/20231130"
cp_endpoint = f"https://generativeai.{region}.oci.oraclecloud.com/20231130"
profile = os.environ.get("OCI_PROFILE", "DEFAULT")  # replace with your profile name if not using default
compartment_id = os.environ.get("OCI_COMPARTMENT_ID")
project_id = os.environ.get("OCI_PROJECT_ID")




query = "What is your question?" # <-- Replace with actual question/query
res = dp_client.vector_stores.search(
    vector_store_id=vector_store_id,
    query=query,
    max_num_results=10,
    rewrite_query=False
)