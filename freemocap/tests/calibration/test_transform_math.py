import pytest

from freemocap.core.tasks.calibration.shared.transform_math import build_maximum_spanning_tree


def test_disconnected_graph_reports_camera_ids():
    with pytest.raises(ValueError, match=r"no shared board observations.*'e2ef': 'e2ef'"):
        build_maximum_spanning_tree(
            connection_counts={("a61c", "1976"): 183, ("1976", "a61c"): 183},
            n_nodes=4,
            node_ids=["e2ef", "a61c", "9cf4", "1976"],
        )
