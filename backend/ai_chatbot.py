import os
from typing import List, Dict, Optional
import requests
import re
from prompts import prompt_array
from print_log import Logger
logger = Logger(False)

class AIChatbot:
    """AI Chatbot for helping with competitive programming and DSA"""
    
    def __init__(self, model: str = "openai/gpt-6-luna", api_key: Optional[str] = None):
        self.model = model
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")

    def preprocess_markdown(self,text: str) -> str:
        """
        Cleans up AI output for Markdown rendering.
        - Normalizes line breaks
        - Wraps code snippets properly
        - Adds spacing for headings/lists
        """
        if not text:
            return ""

        # Normalize line endings
        text = text.replace('\r\n', '\n').strip()
        # Ensure code blocks are fenced properly
        text = re.sub(r'```(\s*\n)?', '```\n', text)
        # Add spacing before headers if missing
        text = re.sub(r'(?<!\n)#', '\n#', text)
        # Add newlines around lists and code blocks for better rendering
        text = re.sub(r'(\n\s*[-*]\s)', r'\n\1', text)
        text = re.sub(r'(```[\s\S]*?```)', r'\n\1\n', text)

        # Optionally convert to HTML-safe markdown (if you want to send HTML)
        # html = markdown.markdown(text, extensions=['fenced_code', 'tables'])
        # return html

        return text

    def get_response(self, user_message: str, user_history: List[Dict], cohort:int, model:str, 
                     problem_context: Optional[str] = None, code_context: Optional[str] = None, error_context: Optional[str] = None) -> str:
        """Get AI response from OpenRouter"""
        enhanced_message = user_message
        if problem_context:
            enhanced_message += f"\n\n**Problem Description:**\n```\n{problem_context}\n```"
        if code_context:
            enhanced_message += f"\n\n**Current Code:**\n```\n{code_context}\n```"
        if error_context:
            enhanced_message += f"\n\n**Error/Output:**\n```\n{error_context}\n```"

        try:
            # Prepare messages for API call
            user_history.insert(0,{'role': 'system','content': prompt_array[cohort-1]})
            user_history.append({'role': 'user','content': enhanced_message})
            response_text = self._openrouter_request(user_history,model)
            # response_text = self.preprocess_markdown(response_text)
            
            return response_text
        except Exception as e:
            logger.log("AI ERROR",f"{str(e)}")
            return "Sorry, I couldn't connect to the AI service right now."
    
    def _openrouter_request(self, messages: List[Dict], model:str) -> str:
        """Send conversation to OpenRouter and get model response"""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": messages
        }

        response = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=payload)
        if response.status_code == 200:
            data = response.json()
            return data["choices"][0]["message"]["content"]
        else:
            raise Exception(f"OpenRouter API Error: {response.text}")
    
    def simplify_error(self,raw_stack_trace):
        system_prompt = '''You are an error simplification assistant for students.
        Instructions:
        1) extract line numbers from Python, Java, or C++ stack traces and explain the core issue simply in the exact format :
            'line [number] : [one-sentence beginner-friendly explanation]'.
        2) Only Give a markdown version of the explanation, with line numbers in bold and explanations in italics.
        3) outputting absolutely nothing else.
        '''
        
        try:
            payload = {"model": self.model,
                "messages":[{"role": "system", "content": system_prompt},
                            {"role": "user", "content": f"Simplify this error:\n\n{raw_stack_trace}"}],
                "max_tokens":300,
                "reasoning": {
                    "effort": "minimal"
                }
            }
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json"
            }
            response = requests.post("https://openrouter.ai/api/v1/chat/completions",headers=headers,json=payload)
                
            data = response.json()
            
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            logger.log("AI",f"OpenAI API failed: {e}")
            return raw_stack_trace # Fallback to raw error if the API call fails
        
    def get_complexity(self,code:str, language:str):
        system_prompt =f"""Analyze the following {language} code and provide:
1. Time Complexity (Big O notation)
2. Space Complexity (Big O notation)
3. Brief explanation of your analysis
Code:
{code}
NOTES:
Give complexity for the given code only, do not assume any external factors or constraints.
Provide response in JSON format with keys: time_complexity, space_complexity, explanation. 
NOTE: DO NOT ADD ANY TEXT IN YOUR RESPONSE ONLY GIVE A VALID JSON. GIVE EMPTY JSON IN EVENT OF AN ERROR.
"""
        
        try:
            payload = {"model": self.model,
                "messages":[{"role": "system", "content": system_prompt}],
                "max_tokens":300,
                "reasoning": {
                    "effort": "minimal"
                }
            }
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json"
            }
            response = requests.post("https://openrouter.ai/api/v1/chat/completions",headers=headers,json=payload)
                
            data = response.json()
            
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            logger.log("AI",f"OpenAI API failed: {e}")
            return {}