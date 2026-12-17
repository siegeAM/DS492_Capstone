import ollama

response = ollama.chat(
    model='llama3.2',
    messages=[{'role': 'user', 'content': 'why does elizabeth choose darcy'}]
)

print(response['message']['content'])