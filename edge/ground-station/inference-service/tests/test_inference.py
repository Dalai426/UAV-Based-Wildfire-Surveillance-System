import pytest
import torch
import torchvision
import torch.nn as nn
import cv2
from PIL import Image
from torchvision.transforms import v2
from inference import CustomModel

pytestmark = [pytest.mark.unit, pytest.mark.black_box]


def test_inference_preprocessing():
    model = CustomModel(weights_path="../models/mobilenet_v2_flame3.pth") 
    assert model is not None
    img = model.img_transform(Image.open("/sample_frame.jpg"))
    assert img.shape == (3, 224, 224) 
    assert img.dtype == torch.float32
    assert torch.all((img >= 0) & (img <= 1)) 
    assert model.predict(cv2.imread("/sample_frame.jpg")) is not None


#def test_inference_event_window():
