"""Scenario arithmetic. Inputs are planning assumptions, not benchmark measurements."""
import argparse
import json
import math

def size(users, photos, minutes, retry, call_seconds, observers, poll, utilization):
    if min(users,photos,minutes,call_seconds,poll)<=0 or observers<0 or not 0<=retry<=1 or not 0<utilization<=1:
        raise ValueError("Invalid scenario")
    rate=users*photos/(minutes*60)
    calls=3+2*retry
    return dict(upload_per_second=round(rate,3),status_reads_per_second=round(observers/poll,2),
                model_calls_per_minute=round(rate*calls*60,1),mean_service_seconds=round(calls*call_seconds,1),
                offered_concurrency=round(rate*calls*call_seconds,2),
                target_model_slots=math.ceil(rate*calls*call_seconds/utilization))

if __name__=="__main__":
    p=argparse.ArgumentParser()
    for name,default in dict(users=60,photos=3,minutes=15,retry=.2,call_seconds=8,observers=60,poll=4,utilization=.7).items():
        p.add_argument("--"+name.replace("_","-"),default=default,type=type(default))
    print(json.dumps(size(**vars(p.parse_args())),indent=2))
