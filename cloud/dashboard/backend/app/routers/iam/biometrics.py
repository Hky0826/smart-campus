"""Biometric face photo, live enrollment, video enrollment, and re-embedding endpoints."""

from fastapi import APIRouter

from .common import *  # noqa: F401,F403

router = APIRouter()

@router.post("/users/{user_id}/upload-photo")
@router.post("/users/{user_id}/enroll-face", include_in_schema=False)
def upload_user_face_photo(
    user_id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    pose: str = Form("front"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin)
):
    valid_poses = {"front", "left_30", "right_30", "left_60", "right_60", "slightly_up", "slightly_down", "low_light"}
    if pose not in valid_poses:
        raise HTTPException(status_code=400, detail=f"Invalid enrollment pose: {pose}")

    user = db.query(User).filter_by(user_id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Read uploaded file
    try:
        file_bytes = _read_bounded(file.file, settings.MAX_BIOMETRIC_BYTES)
        nparr = np.frombuffer(file_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(status_code=400, detail="Invalid image file format")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid image upload")

    # Detect and align first; all model work is staged before old templates are touched.
    crop = None
    try:
        detector = get_yunet_detector()
        faces = detector.detect(img)

        if faces and len(faces) > 0:
            # Sort by bounding box area to get the largest face
            faces.sort(key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]), reverse=True)
            f = faces[0]
            bbox = f["bbox"]
            x1, y1, x2, y2 = [int(v) for v in bbox]
            h_img, w_img = img.shape[:2]
            x1 = max(0, x1)
            y1 = max(0, y1)
            x2 = min(w_img, x2)
            y2 = min(h_img, y2)
            raw_crop = img[y1:y2, x1:x2]

            if raw_crop.size > 0:
                crop = extract_aligned_face(img, f)
        else:
            raise HTTPException(status_code=400, detail=f"Enrollment failed: {pose}: no face detected")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Enrollment failed; image could not be processed") from exc

    if crop is None or crop.size == 0:
        raise HTTPException(status_code=400, detail=f"Enrollment failed: {pose}: could not extract a usable face")

    crops = {pose: crop}
    if pose == "front":
        low_light_crop = np.clip(crop.astype(np.float32) * 0.4, 0, 255).astype(np.uint8)
        crops["low_light"] = low_light_crop
    _replace_user_enrollment(db, user, crops, merge_existing=True)

    if _PUSH_SYNC_AVAILABLE and _push_sync_to_all_edges is not None:
        background_tasks.add_task(_push_sync_to_all_edges)

    return {
        "detail": f"Face photo for {pose} uploaded and Face ID templates updated successfully",
        "face_enrolled": user.face_enrolled,
        "imagepath": user.imagepath
    }


@router.get("/users/{user_id}/images/{pose}", include_in_schema=False)
def download_user_face_image(
    user_id: int,
    pose: str,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_content_admin),
):
    from app.models.models import UserImage
    image = db.query(UserImage).filter_by(user_id=user_id, template_name=pose).first()
    if not image:
        raise HTTPException(status_code=404, detail="Biometric image not found")
    path = safe_existing_path("faces", image.image_path)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline"})


@router.post("/users/{user_id}/enroll-live/start")
def enroll_live_start(
    user_id: int,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin)
):
    user = db.query(User).filter_by(user_id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    start_live_session(user_id)
    return {"detail": "Live face enrollment session started. Temp data cleared."}


@router.post("/users/{user_id}/enroll-live/frame")
def enroll_live_frame(
    user_id: int,
    target_pose: str = Query(...),
    force_capture: bool = Query(False),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin)
):
    if target_pose not in ALL_VALID_LIVE_POSES:
        raise HTTPException(status_code=400, detail=f"Invalid target pose. Must be one of: {sorted(ALL_VALID_LIVE_POSES)}")

    user = db.query(User).filter_by(user_id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    try:
        file_bytes = _read_bounded(file.file, settings.MAX_BIOMETRIC_BYTES)
        nparr = np.frombuffer(file_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(status_code=400, detail="Invalid image frame")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid image upload") from exc

    detector = get_yunet_detector()
    return process_live_frame(
        user_id=user_id,
        target_pose=target_pose,
        img=img,
        detector=detector,
        force_capture=force_capture,
    )


@router.get("/users/{user_id}/enroll-live/progress")
def enroll_live_progress(
    user_id: int,
    current_admin=Depends(verify_system_admin)
):
    return {"progress": live_enrollment_progress.get(user_id, 0)}


@router.post("/users/{user_id}/enroll-live/complete")
def enroll_live_complete(
    user_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin)
):
    live_enrollment_progress[user_id] = 10
    try:
        user = db.query(User).filter_by(user_id=user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        try:
            crops = prepare_crops_for_commit(user_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        live_enrollment_progress[user_id] = 55
        _replace_user_enrollment(db, user, crops)
        live_enrollment_progress[user_id] = 100
        clear_live_session(user_id)

        if _PUSH_SYNC_AVAILABLE and _push_sync_to_all_edges is not None:
            background_tasks.add_task(_push_sync_to_all_edges)

        return {
            "detail": "Live face enrollment completed successfully.",
            "face_enrolled": user.face_enrolled,
            "enrolled_poses": sorted(crops.keys()),
            "imagepath": user.imagepath
        }
    finally:
        live_enrollment_progress.pop(user_id, None)


@router.post("/users/{user_id}/enroll-video")
def enroll_user_video(
    user_id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin)
):
    user = db.query(User).filter_by(user_id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    import tempfile
    temp_video = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4")
    try:
        temp_video.write(_read_bounded(file.file, settings.MAX_SURVEILLANCE_BYTES * 10))
        temp_video.close()
    except HTTPException:
        try:
            temp_video.close()
            os.unlink(temp_video.name)
        except OSError:
            pass
        raise
    except Exception:
        try:
            temp_video.close()
            os.unlink(temp_video.name)
        except OSError:
            pass
        raise HTTPException(status_code=400, detail="Invalid video upload")

    cap = cv2.VideoCapture(temp_video.name)
    if not cap.isOpened():
        cap.release()
        try:
            os.unlink(temp_video.name)
        except OSError:
            pass
        raise HTTPException(status_code=400, detail="Could not open video file.")

    required_poses = ["front", "left_30", "right_30", "left_60", "right_60", "slightly_up"]
    harvested_crops = {}
    harvested_blurs = {}

    try:
        detector = get_yunet_detector()
        frame_idx = 0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        # Sample no more than roughly 60 frames; detector inference dominates runtime.
        frame_step = max(2, int(np.ceil(total_frames / 60))) if total_frames else 2

        while True:
            ret, frame = cap.read()
            if not ret:
                break

            frame_idx += 1
            if frame_idx % frame_step != 0:
                continue

            try:
                faces = detector.detect(frame)
            except Exception:
                continue

            if not faces:
                continue

            faces.sort(key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]), reverse=True)
            face = faces[0]
            bbox = face["bbox"]
            x1, y1, x2, y2 = [int(v) for v in bbox]
            h_img, w_img = frame.shape[:2]
            x1 = max(0, x1)
            y1 = max(0, y1)
            x2 = min(w_img, x2)
            y2 = min(h_img, y2)
            crop = frame[y1:y2, x1:x2]

            if crop.size == 0 or (x2 - x1) < 100 or (y2 - y1) < 100:
                continue

            gray_crop = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            blur_score = float(cv2.Laplacian(gray_crop, cv2.CV_64F).var())
            if blur_score < 50.0:
                continue

            landmarks = face["landmarks"]
            # Sort eye coordinates so left_eye_x is always viewer's left (smaller x)
            left_eye_x = float(min(landmarks[0][0], landmarks[1][0]))
            right_eye_x = float(max(landmarks[0][0], landmarks[1][0]))
            
            left_eye_y = float(landmarks[0][1])
            right_eye_y = float(landmarks[1][1])
            
            nose_x = float(landmarks[2][0])
            nose_y = float(landmarks[2][1])
            
            eye_y = (left_eye_y + right_eye_y) / 2.0
            mouth_y = (float(landmarks[3][1]) + float(landmarks[4][1])) / 2.0

            denom_yaw = right_eye_x - left_eye_x
            yaw_ratio = float((nose_x - left_eye_x) / denom_yaw if denom_yaw != 0 else 0.5)

            denom_pitch = mouth_y - eye_y
            pitch_ratio = float((nose_y - eye_y) / denom_pitch if denom_pitch != 0 else 0.5)

            detected_pose = "unknown"
            if pitch_ratio < 0.40:
                detected_pose = "slightly_up"
            else:
                if yaw_ratio < 0.28:
                    detected_pose = "right_60"
                elif yaw_ratio < 0.40:
                    detected_pose = "right_30"
                elif yaw_ratio > 0.72:
                    detected_pose = "left_60"
                elif yaw_ratio > 0.60:
                    detected_pose = "left_30"
                else:
                    detected_pose = "front"

            if detected_pose in required_poses:
                aligned_crop = extract_aligned_face(frame, face)
                existing_blur = harvested_blurs.get(detected_pose, 0.0)
                if detected_pose not in harvested_crops or blur_score > existing_blur:
                    harvested_crops[detected_pose] = aligned_crop.copy()
                    harvested_blurs[detected_pose] = blur_score

            # low_light is derived below; six required poses are enough to finish.
            if len(harvested_crops) == len(required_poses):
                break
    finally:
        cap.release()
        try:
            os.unlink(temp_video.name)
        except Exception:
            pass

    missing = [p for p in required_poses if p not in harvested_crops]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Video processed, but failed to capture all required poses. Missing: {', '.join(missing)}. "
                   f"Please record a video where you face the camera directly, turn fully to the left, "
                   f"turn fully to the right, and look slightly up."
        )

    front_crop = harvested_crops["front"]
    low_light_crop = np.clip(front_crop.astype(np.float32) * 0.4, 0, 255).astype(np.uint8)
    harvested_crops["low_light"] = low_light_crop

    _replace_user_enrollment(db, user, harvested_crops)

    if _PUSH_SYNC_AVAILABLE and _push_sync_to_all_edges is not None:
        background_tasks.add_task(_push_sync_to_all_edges)

    return {
        "detail": "Video face enrollment completed successfully.",
        "face_enrolled": user.face_enrolled,
        "imagepath": user.imagepath
    }


@router.post("/users/reembed-all")
@router.post("/users/reembed-all/")
def reembed_all_users(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin)
):
    try:
        from app.models.models import UserImage
        images = db.query(UserImage).all()
        if not images:
            return {"detail": "No enrolled images found in database."}

        from app.services.multi_model_embeddings import MultiModelEmbeddingService
        result = MultiModelEmbeddingService().reembed_all(db)
        if result["errors"]:
            raise HTTPException(status_code=400, detail="; ".join(result["errors"]))
        if not result["committed"]:
            raise HTTPException(status_code=400, detail="No enrollment templates were re-embedded.")
        if _PUSH_SYNC_AVAILABLE and _push_sync_to_all_edges is not None:
            background_tasks.add_task(_push_sync_to_all_edges)
        return {
            "detail": f"Successfully re-embedded {result['written']} model templates for all users. Edge sync triggered."
        }

    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Re-embedding failed: {str(e)}")
