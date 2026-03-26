from ultralytics import YOLO

# Initialize the model with pre-trained weights (Nano version)
# Note: 'yolo26n.pt' is treated as the specific custom/future model file.
model = YOLO('yolo26n.pt') 

# Execute Training
results = model.train(
    data='/content/VEHICLE-1/data.yaml', 
    epochs=100, 
    imgsz=640,
    device=0, 
    batch=16, 
    name='my_vehicle_model' )