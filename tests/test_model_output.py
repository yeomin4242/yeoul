import unittest
from server.translation.model_output import VisibleText


class VisibleTextTests(unittest.TestCase):
    def stream(self,text,width):
        output=VisibleText();return ''.join(output.push(text[i:i+width]) for i in range(0,len(text),width))+output.finish()

    def test_leading_control_markers_never_reach_deltas_or_final(self):
        for width in range(1,24):
            self.assertEqual(self.stream('</think>\n\n무엇',width),'무엇')
            self.assertEqual(self.stream(' <think>hidden draft </think>\n["번역"]',width),'["번역"]')
            self.assertEqual(self.stream('</think></think>Done.',width),'Done.')
            self.assertEqual(self.stream('<think>unfinished',width),'')
            self.assertEqual(self.stream('</thi',width),'')

    def test_ordinary_xml_and_literal_quoted_tags_are_preserved(self):
        for text in ['<p>translation</p>','"<think> is a tag"','Use </think> here.','["literal <think>"]','한국어 번역']:
            for width in (1,3,20):self.assertEqual(self.stream(text,width),text)

