import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from google.api_core.exceptions import NotFound
from cloud_runtime import CloudRun
import control


class ReviewTests(unittest.TestCase):
    def test_worker_waits_without_a_decision_and_only_then_continues(self):
        worker = object.__new__(CloudRun)
        worker.spec = {'output_prefix': 'approved'}
        worker.lock = threading.RLock()
        worker.state = {}
        worker.progress = Mock()
        worker.put_status = Mock()
        worker.bucket = Mock()
        worker.bucket.blob.return_value.download_as_bytes.side_effect = [
            NotFound('not decided'), json.dumps({'review_key': 'update-000096', 'action': 'continue'}).encode()]
        with patch('cloud_runtime.time.sleep') as sleep:
            self.assertEqual(worker.review_checkpoint('update-000096', 1, 96, 1), 'continue')
            sleep.assert_called_once_with(3)
        self.assertFalse(worker.state['awaiting_review'])

    def test_stale_review_cannot_advance_training(self):
        with TemporaryDirectory() as directory, patch.object(control, 'OUTPUT', Path(directory)):
            Path(directory, 'launch.json').write_text(json.dumps({'name': 'current', 'prefix': 'p', 'training': {'mode':'iterative'}}))
            bucket = Mock()
            with patch.object(control, 'client') as client, patch.object(control, 'read_cloud', return_value={'awaiting_review':True,'review_key':'update-000192'}):
                client.return_value.bucket.return_value = bucket
                with self.assertRaises(ValueError):
                    control.decide({'job_name':'current','action':'continue','review_key':'update-000096'})
                bucket.blob.assert_not_called()

    def test_stop_request_is_scoped_to_current_job_and_durable(self):
        with TemporaryDirectory() as directory, patch.object(control, 'OUTPUT', Path(directory)):
            Path(directory, 'launch.json').write_text(json.dumps({'name':'current','prefix':'p','training':{'mode':'iterative'}}))
            with patch.object(control, 'client') as client:
                with self.assertRaises(ValueError):
                    control.decide({'job_name':'old','action':'stop'})
                control.decide({'job_name':'current','action':'stop'})
                bucket = client.return_value.bucket.return_value
                bucket.blob.assert_called_once_with('p/control/stop.json')
                kwargs = bucket.blob.return_value.upload_from_string.call_args.kwargs
                self.assertEqual(kwargs['if_generation_match'], 0)


if __name__ == '__main__':
    unittest.main()
