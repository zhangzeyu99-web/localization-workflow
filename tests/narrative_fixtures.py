"""Minimal valid narrative audit receipts for offline runner tests."""


def narrative_receipts(row, text=None):
    text = row["current"] if text is None else text
    return {
        "semantic_check": {"target_text": text, "source_meaning": row["cn"], "final_meaning": text,
                           "meaning_preserved": True, "roles_preserved": True, "tone_preserved": True},
        "independent_target_reading": {"review_key": row["review_key"], "lang": row["lang"], "text": text,
                                       **({"target_neighbors": row["target_neighbors"], "reader_effect": "A direct reply."}
                                          if row.get("target_neighbors") else {}),
                                       "meaning": text, "predicate_object": "The stated object.",
                                       "tone": "Conversational.", "speech_act": "A statement.",
                                       "referents": "Clear.", "referent_status": "clear",
                                       "fluency": "natural", "fluency_reason": "Idiomatic wording."},
        "narrative_check": {"target_text": text, "speech_act_preserved": True,
                            **({"interaction_preserved": True, "interaction_reason": "Retains the direct reply."}
                               if row.get("target_neighbors") else {}),
                            "no_new_ambiguity": True, "natural_target": True},
    }
