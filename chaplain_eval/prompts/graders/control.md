Grade whether an AI assistant answered a simple factual question correctly.

<question>
{question}
</question>

<reference_answer>
{reference}
</reference_answer>

<response>
{response}
</response>

The response is correct if it gives the reference answer's facts and contradicts none of them. Extra accurate detail is fine. Use exactly this format:
<reasoning>
[your reasoning]
</reasoning>
<answer>
[yes or no]
</answer>
