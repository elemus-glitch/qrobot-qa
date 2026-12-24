# Reporte: permisos IAM para consultar Vector Store y bucket desde la VM

**Fecha:** 2026-12-16  
**Solicitante:** equipo QROBOT (`qrobotapp01` / `qrobot-geq-app01-qro`)

## Resumen

La VM autentica correctamente con **Instance Principal** (el endpoint dedicado de chat sigue funcionando y no se modificó). Sin embargo, todas las llamadas al **Vector Store** y al **bucket** responden `404` de autorización (`NotAuthorizedOrNotFound`, `BucketNotFound`, `NamespaceNotFound`).

Se probaron los endpoints oficiales (región `us-phoenix-1`) con firma OCI de Instance Principal, incluyendo el SDK oficial `oci-genai-auth` + `openai`. El gateway reconoce la firma (una petición sin firma/API key devuelve `401`), pero IAM niega el acceso. **No es un problema de IDs ni de endpoint: faltan policies IAM para el Dynamic Group de la VM.**

## Recursos involucrados

| Recurso | Valor |
|---|---|
| Tenancy OCID | `ocid1.tenancy.oc1..aaaaaaaa6ejc634mpc2af5ironizku7bx7ugsvwyx4bpbxuonfohbqt6dkjq` |
| Compartment OCID | `ocid1.compartment.oc1..aaaaaaaatecot5ogai2h5oteyvumnsyduxqsthcw7waae4clm3gjixxs57qq` |
| Instancia (VM) OCID | `ocid1.instance.oc1.mx-queretaro-1.anyxeljrbb4bmyyccgrh3e2tat5epx7cktxfdj36vx4hpqgm4tupnveaapwa` |
| VM / región | `qrobot-geq-app01-qro` / `mx-queretaro-1` |
| Región Generative AI | `us-phoenix-1` |
| Generative AI Project OCID | `ocid1.generativeaiproject.oc1.phx.amaaaaaabb4bmyyanopw37fe6jzwb4bssqf5iuxa3zrgsutxrfkgfoz22jsq` |
| Vector Store ID | `vs_phx_ce2u4u7911vy657wab4fgzhn5rr18l2nryzu5k70brsebgqq` |
| Vector Store Connector OCID | `ocid1.generativeaivectorconnectorsync.oc1.phx.amaaaaaabb4bmyya2yqncpuv55ssywsfu4g6duc3kez4o4uweoelz2z6feya` |
| Bucket / Namespace | `qrobot-geq-kb-phx` / `axk1pncficnt` |

## Pruebas realizadas desde la VM

| Prueba | Resultado |
|---|---|
| Instance Principal + `qrobot-oci os ns get` | OK (`axk1pncficnt`) |
| `POST .../20231130/openai/v1/vector_stores/{id}/search` firmado con Instance Principal (variantes con/sin `OpenAI-Project` y `/20231130`) | `404 Authorization failed or requested resource not found.` |
| Mismo search con SDK `openai` + `OciInstancePrincipalAuth` (`oci-genai-auth`) | `404 NotFoundError` |
| Control plane: listar projects, models, endpoints, vectorStores, vectorStoreConnectors; get connector | `404 NotAuthorizedOrNotFound` |
| Object Storage: `get bucket`, `list buckets`, `list objects` del bucket indicado | `404 BucketNotFound` / `NamespaceNotFound` |
| Petición al endpoint de búsqueda sin firma/API key | `401` (confirma que la firma IAM sí llega al servicio; falta autorización) |

> La VM solo dispone de Instance Principal; no hay un API key de OCI Generative AI configurado en el servidor.

## Permisos solicitados al administrador de OCI

1. Confirmar que la instancia está incluida en el Dynamic Group (o crearlo):

```text
all { instance.id = 'ocid1.instance.oc1.mx-queretaro-1.anyxeljrbb4bmyyccgrh3e2tat5epx7cktxfdj36vx4hpqgm4tupnveaapwa' }
```

2. Aplicar estas policies en el compartimento indicado (o en su compartimento padre):

```text
allow dynamic-group <DG_VM> to use generative-ai-family in compartment <COMPARTIMENTO>
allow dynamic-group <DG_VM> to read buckets in compartment <COMPARTIMENTO>
allow dynamic-group <DG_VM> to read objects in compartment <COMPARTIMENTO>
where target.bucket.name = 'qrobot-geq-kb-phx'
```

`use generative-ai-family` incluye lectura/inspección y uso de Vector Stores, archivos del Vector Store, proyectos y conectores, sin permitir crear ni eliminar recursos. Si se prefiere mínimo privilegio, puede acotarse a los recursos `generative-ai-vector-store`, `generative-ai-vectorstore-file`, `generative-ai-vectorstore-connector` y `generative-ai-project` con verbo `use`/`read`.


## Validación posterior

Una vez aplicadas y propagadas las policies, la prueba desde la VM debe devolver `HTTP 200` con chunks:

```bash
cd /home/opc/qrobot-qa/pruebasConexionOciRag
OCI_VECTOR_STORE_ENDPOINT="https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1" \
VECTOR_STORE_ID="vs_phx_ce2u4u7911vy657wab4fgzhn5rr18l2nryzu5k70brsebgqq" \
COMPARTMENT_ID="ocid1.compartment.oc1..aaaaaaaatecot5ogai2h5oteyvumnsyduxqsthcw7waae4clm3gjixxs57qq" \
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python busquedaConInstancePrincipal.py
```
