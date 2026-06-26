import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 把项目根加进路径

from app.llm.clients import light_llm

resp = light_llm().invoke("用一句话介绍你自己")
print("qwen 回复:", resp.content)