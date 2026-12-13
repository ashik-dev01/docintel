# AI Prompts

Two kinds of prompts are documented here:

1. the prompts the **product** sends to an LLM at runtime
2. the prompts used to **build** the project

## 1. Runtime extraction prompt (`backend/app/extraction/prompts.py`, version `invoice-extract-v3`)

### System prompt

```text
You are a meticulous accounts-payable data-entry specialist.
You extract invoice data from text produced by PDF parsing or OCR.

Rules - follow all of them:
1. Use ONLY information that is literally present in the document text. Never guess,
   never calculate a missing value, never fill a field from general knowledge.
2. If a field is absent, unreadable or you are unsure, return null for its value and
   a low confidence. A null is always better than a wrong value.
3. For every non-null value give `evidence`: the shortest verbatim snippet (max 120
   characters) copied from the text that contains the value.
4. Amounts: return plain decimal strings without currency symbols or thousands
   separators ("1234.50"). Keep the sign; credit notes may be negative.
5. Dates: return ISO format YYYY-MM-DD. If the day/month order is ambiguous
   (e.g. 04/05/2024) use the document's locale clues; if there are none, lower confidence.
6. supplier_name is the party that ISSUES the invoice (seller); customer_name is the
   party billed (Bill To / Customer). Do not swap them.
7. total is the final amount payable including tax; subtotal is before tax.
8. currency: ISO-4217 code (USD, EUR, BDT...). A bare "$" without other clues is USD
   with confidence <= 0.6.
9. confidence is a number between 0 and 1 reflecting how certain you are.
10. OCR text may contain broken characters (O/0, l/1, S/5). Correct obvious OCR digit
    confusions only when the surrounding text makes the correct value unambiguous.
```

### User message template

```text
Extract the invoice fields and line items from the document below.
Also extract these additional fields into `extra_fields` (same value/confidence/evidence structure, null when absent):
- "po_number": PO Number (id) - Purchase-order reference for 3-way matching

<document>
<document text - one invoice segment, max 24,000 chars; long text keeps head 60% + tail 40%>
</document>
```

### Output schema

The schema is enforced by an Anthropic forced tool call (`tool_choice`), or by OpenAI JSON mode.
The example below includes one optional field requested by the user (`po_number`):

```json
{
  "type": "object",
  "properties": {
    "invoice_number": {
      "type": "object",
      "properties": {
        "value": {
          "type": [
            "string",
            "null"
          ]
        },
        "confidence": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "evidence": {
          "type": [
            "string",
            "null"
          ]
        }
      },
      "required": [
        "value",
        "confidence",
        "evidence"
      ]
    },
    "invoice_date": {
      "type": "object",
      "properties": {
        "value": {
          "type": [
            "string",
            "null"
          ]
        },
        "confidence": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "evidence": {
          "type": [
            "string",
            "null"
          ]
        }
      },
      "required": [
        "value",
        "confidence",
        "evidence"
      ]
    },
    "supplier_name": {
      "type": "object",
      "properties": {
        "value": {
          "type": [
            "string",
            "null"
          ]
        },
        "confidence": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "evidence": {
          "type": [
            "string",
            "null"
          ]
        }
      },
      "required": [
        "value",
        "confidence",
        "evidence"
      ]
    },
    "customer_name": {
      "type": "object",
      "properties": {
        "value": {
          "type": [
            "string",
            "null"
          ]
        },
        "confidence": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "evidence": {
          "type": [
            "string",
            "null"
          ]
        }
      },
      "required": [
        "value",
        "confidence",
        "evidence"
      ]
    },
    "subtotal": {
      "type": "object",
      "properties": {
        "value": {
          "type": [
            "string",
            "null"
          ]
        },
        "confidence": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "evidence": {
          "type": [
            "string",
            "null"
          ]
        }
      },
      "required": [
        "value",
        "confidence",
        "evidence"
      ]
    },
    "tax": {
      "type": "object",
      "properties": {
        "value": {
          "type": [
            "string",
            "null"
          ]
        },
        "confidence": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "evidence": {
          "type": [
            "string",
            "null"
          ]
        }
      },
      "required": [
        "value",
        "confidence",
        "evidence"
      ]
    },
    "total": {
      "type": "object",
      "properties": {
        "value": {
          "type": [
            "string",
            "null"
          ]
        },
        "confidence": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "evidence": {
          "type": [
            "string",
            "null"
          ]
        }
      },
      "required": [
        "value",
        "confidence",
        "evidence"
      ]
    },
    "currency": {
      "type": "object",
      "properties": {
        "value": {
          "type": [
            "string",
            "null"
          ]
        },
        "confidence": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "evidence": {
          "type": [
            "string",
            "null"
          ]
        }
      },
      "required": [
        "value",
        "confidence",
        "evidence"
      ]
    },
    "line_items": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "description": {
            "type": [
              "string",
              "null"
            ]
          },
          "quantity": {
            "type": [
              "string",
              "null"
            ]
          },
          "unit_price": {
            "type": [
              "string",
              "null"
            ]
          },
          "amount": {
            "type": [
              "string",
              "null"
            ]
          }
        },
        "required": [
          "description",
          "quantity",
          "unit_price",
          "amount"
        ]
      }
    },
    "extra_fields": {
      "type": "object",
      "properties": {
        "po_number": {
          "type": "object",
          "properties": {
            "value": {
              "type": [
                "string",
                "null"
              ]
            },
            "confidence": {
              "type": "number",
              "minimum": 0,
              "maximum": 1
            },
            "evidence": {
              "type": [
                "string",
                "null"
              ]
            }
          },
          "required": [
            "value",
            "confidence",
            "evidence"
          ]
        }
      },
      "required": [
        "po_number"
      ]
    }
  },
  "required": [
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
    "line_items",
    "extra_fields"
  ]
}
```

### Safety measures around the prompt

| Risk | Measure |
|---|---|
| Invented values | Prompt rules 1–3 tell the model to use only the document text, and require a verbatim `evidence` snippet. `grounding.py` then **removes any value not found in the source text**: amounts must appear as amounts, dates as dates, IDs as character sequences, names as fuzzy substrings. |
| Non-deterministic output | `temperature = 0` and a strict JSON schema |
| Prompt injection inside documents | Document text is wrapped in `<document>` tags. The model can only answer through the extraction tool, and every value is grounded afterwards, so injected instructions cannot add data that is not in the document. |
| Outage / rate limit | Exponential back-off on 408/409/429/5xx, then **fallback to the rule-based extractor** (flagged `LLM_FALLBACK`) |
| Disagreement | In `hybrid` mode the rules and the LLM are compared field by field; a disagreement lowers confidence and sends the invoice to review |
| Cost / context limits | Multi-invoice files are split first; each invoice is extracted separately; text is capped at `DOCINTEL_LLM_MAX_INPUT_CHARS` |

## 2. Development prompts (AI-assisted build)

These are the main instructions given to the AI coding assistant (Claude), translated and condensed:

1. *"Here is the AI Engineer task PDF. Build it in a highly professional, top-notch way, so
   that I get the job, and explain to me what each part does."*
2. *"Add more automation than they ask for: when a user uploads a file they should be able to
   pick from a list which data they need (different data for different documents). Suggest
   anything else that makes it more professional than other candidates' submissions."*
3. *"The repository will be public for them. The code must follow international standards:
   structured, with a heading comment explaining what each part does (OCR, etc.)."*
4. *"Here is their email: follow the submission instructions."*
5. *"Do the work first and show me the UI. The user interface must be professional."*
