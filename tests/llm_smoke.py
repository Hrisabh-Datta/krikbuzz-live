"""Optional configured-provider smoke test (uses real LLM API credits, no secrets printed)."""
import asyncio
from app.main import load_dotenv, ROOT
from app.ai import AI
from app.cricket import new_innings, delivery

async def main():
    load_dotenv(ROOT/".env")
    ai=AI()
    try:
        if not ai.enabled:
            raise SystemExit("Set LLM_BASE_URL, LLM_API_KEY and LLM_MODEL in .env first.")
        s=new_innings();b=delivery(s,"4")
        _,commentary_mode=await ai.commentary(b)
        _,answer_mode=await ai.answer("Who is the top scorer?",s,[b])
        moderation=await ai.moderate("What a lovely boundary!")
        assert commentary_mode=="llm","Provider did not return a valid commentary selection"
        assert answer_mode=="llm","Provider did not select the verified answer"
        assert moderation is True,"Provider did not allow benign chat"
        print("PASS: configured LLM commentary, grounded Q&A and moderation.")
    finally:
        await ai.close()
if __name__=="__main__":asyncio.run(main())
