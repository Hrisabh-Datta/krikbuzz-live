import json
import os
import unittest
from unittest.mock import patch
import httpx
from app.ai import AI, commentary_options
from app.cricket import new_innings, delivery

class ConstrainedAI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env=patch.dict(os.environ,{"LLM_API_KEY":"mock-key","LLM_BASE_URL":"https://model.invalid/v1","LLM_MODEL":"mock"})
        self.env.start()
        self.ai=AI()
        await self.ai.client.aclose()

    async def asyncTearDown(self):
        await self.ai.close()
        self.env.stop()

    def response(self,content):
        async def handler(request):
            body=json.loads(request.content)
            self.assertIn("Return exactly one allowed ID",body["messages"][0]["content"])
            return httpx.Response(200,json={"choices":[{"message":{"content":content}}]})
        self.ai.client=httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def test_valid_and_hallucinated_commentary(self):
        b=delivery(new_innings(),"4")
        self.response("B")
        line,mode=await self.ai.commentary(b)
        self.assertEqual((line,mode),(commentary_options(b)["B"],"llm"))
        await self.ai.client.aclose()
        self.response("The ball travelled 110m")
        line,mode=await self.ai.commentary(b)
        self.assertEqual((line,mode),(commentary_options(b)["A"],"local"))

    async def test_qa_never_uses_model_numbers(self):
        s=new_innings();b=delivery(s,"4")
        self.response("999 runs, fabricated statistic")
        answer,mode=await self.ai.answer("Who is the top scorer?",s,[b])
        self.assertIn("4 runs",answer)
        self.assertNotIn("999",answer)
        self.assertEqual(mode,"local")

    async def test_provider_moderation_and_fail_closed(self):
        self.response("BLOCK")
        self.assertFalse(await self.ai.moderate("You should not be here"))
        await self.ai.client.aclose()
        self.response("unrecognized")
        self.assertIsNone(await self.ai.moderate("Great game"))

if __name__=="__main__":unittest.main()
