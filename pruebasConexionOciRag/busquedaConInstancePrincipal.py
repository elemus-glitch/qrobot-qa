import json, os, requests, oci

endpoint = os.environ["OCI_VECTOR_STORE_ENDPOINT"].rstrip("/")
store_id = os.environ["VECTOR_STORE_ID"]
compartment_id = os.environ["COMPARTMENT_ID"]
signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()

r = requests.post(
    f"{endpoint}/vector_stores/{store_id}/search",
    json={
        "query": "¿Cuáles son los requisitos para dar de alta un vehículo nuevo?",
        "max_num_results": 5,
    },
    headers={
        "Content-Type": "application/json",
        "opc-compartment-id": compartment_id,
    },
    auth=signer,
    timeout=30,
)
print("HTTP", r.status_code)
print(json.dumps(r.json(), ensure_ascii=False, indent=2)[:4000])